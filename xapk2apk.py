#!/usr/bin/env python3
"""xapk2apk —— 把 XAPK（分包/单包）转换成一个可被 `adb install` 直接安装的 APK。

工作原理：
  * XAPK 本质是 ZIP，里面含 manifest.json 以及一个或多个 .apk。
  * 单包（只有 base，没有 config.* 分包）：直接抽取 base.apk，保留原始签名。
  * 分包（base + config.abi/density/language）：用 APKEditor 合并成一个 APK，
    再用 uber-apk-signer 重新签名（v1+v2+v3）并对齐——否则 Android 会拒装。

依赖：java（必需）。APKEditor.jar 和 uber-apk-signer.jar 会在首次运行时自动从
GitHub 下载并缓存到 ~/.cache/xapk2apk/（之后离线可用）。

用法：
  python3 xapk2apk.py input.xapk
  python3 xapk2apk.py input.xapk -o out.apk -f
  python3 xapk2apk.py input.xapk --install      # 转换后顺便 adb install
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

# 工具的 GitHub 仓库；先查 latest release，失败再用固定版本兜底。
TOOLS = {
    "APKEditor": {
        "repo": "REAndroid/APKEditor",
        "fallback": "https://github.com/REAndroid/APKEditor/releases/download/V1.4.3/APKEditor-1.4.3.jar",
    },
    "uber-apk-signer": {
        "repo": "patrickfav/uber-apk-signer",
        "fallback": "https://github.com/patrickfav/uber-apk-signer/releases/download/1.3.0/uber-apk-signer-1.3.0.jar",
    },
}

DEFAULT_TOOLS_DIR = Path(os.environ.get("XAPK2APK_TOOLS_DIR", Path.home() / ".cache" / "xapk2apk"))


def log(msg: str) -> None:
    print(f"[xapk2apk] {msg}", flush=True)


def die(msg: str, code: int = 1) -> "NoReturn":  # type: ignore[name-defined]
    print(f"[xapk2apk] 错误: {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


# --------------------------------------------------------------------------- #
# 环境与工具
# --------------------------------------------------------------------------- #
def ensure_java() -> None:
    if shutil.which("java") is None:
        die("找不到 java。请先安装 JDK/JRE（合并与签名都依赖它）。")
    try:
        out = subprocess.run(["java", "-version"], capture_output=True, text=True)
        ver = (out.stderr or out.stdout).splitlines()[0] if (out.stderr or out.stdout) else "?"
        log(f"java: {ver.strip()}")
    except Exception:
        pass  # 版本探测失败不致命


def _http_get(url: str, accept_json: bool = False) -> bytes:
    headers = {"User-Agent": "xapk2apk/1.0 (+https://github.com)"}
    if accept_json:
        headers["Accept"] = "application/vnd.github+json"
    req = Request(url, headers=headers)
    with urlopen(req, timeout=60) as resp:
        return resp.read()


def _resolve_jar_url(repo: str) -> str | None:
    """通过 GitHub API 找到 latest release 里那个主 .jar 资源的下载地址。"""
    try:
        data = json.loads(_http_get(f"https://api.github.com/repos/{repo}/releases/latest", accept_json=True))
    except (URLError, HTTPError, ValueError) as e:
        log(f"查询 {repo} 最新版本失败（{e}），将使用固定版本兜底。")
        return None
    candidates = [
        a["browser_download_url"]
        for a in data.get("assets", [])
        if a.get("name", "").endswith(".jar")
        and "-sources" not in a["name"]
        and "-javadoc" not in a["name"]
    ]
    if not candidates:
        return None
    # 优先选名字里带仓库名的（如 APKEditor-x.y.z.jar）
    name = repo.split("/")[-1].lower()
    candidates.sort(key=lambda u: (name not in u.lower(), len(u)))
    return candidates[0]


def _download(url: str, dest: Path) -> None:
    log(f"下载 {url}")
    tmp = dest.with_suffix(dest.suffix + ".part")
    data = _http_get(url)
    tmp.write_bytes(data)
    tmp.replace(dest)
    log(f"已保存 {dest} ({dest.stat().st_size:,} 字节)")


def ensure_tool(name: str, tools_dir: Path) -> Path:
    """返回该工具 jar 的本地路径；缺失则尝试下载。"""
    tools_dir.mkdir(parents=True, exist_ok=True)
    # 已缓存？（按工具名前缀匹配任意版本）
    existing = sorted(tools_dir.glob(f"{name}*.jar"))
    if existing:
        return existing[0]

    spec = TOOLS[name]
    url = _resolve_jar_url(spec["repo"]) or spec["fallback"]
    dest = tools_dir / Path(url).name
    try:
        _download(url, dest)
    except (URLError, HTTPError) as e:
        die(
            f"下载 {name} 失败：{e}\n"
            f"  请手动下载该 jar 放到 {tools_dir}/ ，或用 --tools-dir 指定已有目录。\n"
            f"  地址参考：{spec['fallback']}"
        )
    return dest


# --------------------------------------------------------------------------- #
# XAPK 解析
# --------------------------------------------------------------------------- #
class XapkInfo:
    def __init__(self, package: str | None, version: str | None,
                 apks: list[str], obbs: list[str], has_config_split: bool):
        self.package = package
        self.version = version
        self.apks = apks
        self.obbs = obbs
        self.has_config_split = has_config_split


def inspect_xapk(path: Path) -> XapkInfo:
    if not zipfile.is_zipfile(path):
        die(f"{path} 不是有效的 ZIP/XAPK 文件。")
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        apks = [n for n in names if n.lower().endswith(".apk")]
        obbs = [n for n in names if n.lower().endswith(".obb")]
        package = version = None
        if "manifest.json" in names:
            try:
                m = json.loads(z.read("manifest.json"))
                package = m.get("package_name")
                version = m.get("version_name") or (str(m.get("version_code")) if m.get("version_code") else None)
            except (ValueError, KeyError):
                pass
    if not apks:
        die("XAPK 里没有发现任何 .apk 文件。")
    # config.* 分包说明这是 App Bundle 分包，必须合并。
    has_config_split = any(re.search(r"(^|/)(config\.|split_)", a) for a in apks) or len(apks) > 1
    return XapkInfo(package, version, sorted(apks), sorted(obbs), has_config_split)


def default_output_name(info: XapkInfo, src: Path) -> Path:
    if info.package:
        stem = info.package + (f"_{info.version}" if info.version else "")
    else:
        stem = src.stem
    stem = re.sub(r"[^A-Za-z0-9._+-]", "_", stem)
    return src.with_name(stem + ".apk")


# --------------------------------------------------------------------------- #
# 转换步骤
# --------------------------------------------------------------------------- #
def run(cmd: list[str]) -> None:
    log("运行: " + " ".join(cmd))
    proc = subprocess.run(cmd)
    if proc.returncode != 0:
        die(f"命令失败（退出码 {proc.returncode}）: {' '.join(cmd)}")


def extract_single_apk(xapk: Path, apk_name: str, out: Path) -> None:
    """单包 XAPK：直接抽取那个 APK，保留原始签名。"""
    log(f"单包 XAPK，直接抽取 {apk_name}（保留原始签名）")
    with zipfile.ZipFile(xapk) as z, open(out, "wb") as f:
        with z.open(apk_name) as src:
            shutil.copyfileobj(src, f)


def merge_and_sign(xapk: Path, out: Path, tools_dir: Path, keep_temp: bool) -> None:
    """分包 XAPK：APKEditor 合并 -> uber-apk-signer 重签名对齐。"""
    apkeditor = ensure_tool("APKEditor", tools_dir)
    signer = ensure_tool("uber-apk-signer", tools_dir)

    workdir = Path(tempfile.mkdtemp(prefix="xapk2apk_"))
    try:
        merged = workdir / "merged.apk"
        log("步骤 1/2：用 APKEditor 合并分包……")
        run(["java", "-jar", str(apkeditor), "m", "-i", str(xapk), "-o", str(merged), "-f"])
        if not merged.exists():
            die("合并后未生成 APK，APKEditor 可能失败。")

        signdir = workdir / "signed"
        signdir.mkdir()
        log("步骤 2/2：用 uber-apk-signer 重新签名并对齐（自动生成 debug 密钥）……")
        run(["java", "-jar", str(signer), "--apks", str(merged),
             "--allowResign", "--out", str(signdir)])

        signed = next(iter(sorted(signdir.glob("*[sS]igned.apk"))), None)
        if signed is None:
            die(f"未找到签名后的 APK（查看 {signdir}）。")
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(signed, out)
    finally:
        if keep_temp:
            log(f"保留临时目录：{workdir}")
        else:
            shutil.rmtree(workdir, ignore_errors=True)


def adb_install(apk: Path) -> None:
    if shutil.which("adb") is None:
        log("跳过安装：未找到 adb。请安装 platform-tools 后手动执行："
            f" adb install \"{apk}\"")
        return
    log(f"adb install \"{apk}\"")
    proc = subprocess.run(["adb", "install", "-r", str(apk)])
    if proc.returncode != 0:
        log("adb install 失败。常见原因：没连设备 / 未开 USB 调试 / 签名冲突需先卸载旧版。")


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="把 XAPK 转换成单个可 adb install 的 APK。")
    ap.add_argument("input", type=Path, help="输入的 .xapk 文件")
    ap.add_argument("-o", "--output", type=Path, help="输出 APK 路径（默认：<包名>_<版本>.apk）")
    ap.add_argument("-f", "--force", action="store_true", help="覆盖已存在的输出文件")
    ap.add_argument("--install", action="store_true", help="转换完成后用 adb 安装到已连接设备")
    ap.add_argument("--tools-dir", type=Path, default=DEFAULT_TOOLS_DIR,
                    help=f"存放/查找工具 jar 的目录（默认 {DEFAULT_TOOLS_DIR}）")
    ap.add_argument("--keep-temp", action="store_true", help="保留中间临时文件（排错用）")
    args = ap.parse_args(argv)

    if not args.input.exists():
        die(f"输入文件不存在：{args.input}")
    ensure_java()

    info = inspect_xapk(args.input)
    log(f"包名: {info.package or '?'}  版本: {info.version or '?'}  "
        f"APK 数: {len(info.apks)}  分包: {'是' if info.has_config_split else '否'}")
    if info.obbs:
        log(f"注意：检测到 {len(info.obbs)} 个 OBB 扩展文件，无法并入 APK。"
            " 安装后需另外推送到设备：adb push <name>.obb /sdcard/Android/obb/<包名>/")

    out = args.output or default_output_name(info, args.input)
    if out.exists() and not args.force:
        die(f"输出已存在：{out}（加 -f 覆盖）")

    if info.has_config_split:
        merge_and_sign(args.input, out, args.tools_dir, args.keep_temp)
        log("提示：合并后用的是新的 debug 签名，会以全新应用安装；"
            "若设备上已装有商店版（不同签名），需先卸载旧版再装。")
    else:
        extract_single_apk(args.input, info.apks[0], out)

    log(f"✅ 完成：{out} ({out.stat().st_size:,} 字节)")
    log(f"安装命令：adb install \"{out}\"")

    if args.install:
        adb_install(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
