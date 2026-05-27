# xapk2apk

把 **XAPK**（分包 / 单包）转换成 **一个可被 `adb install` 直接安装的 APK**。

XAPK 本质是个 ZIP，里面装着一个或多个 `.apk`（App Bundle 分包）以及 `manifest.json`。
普通的 `adb install xxx.apk` 无法直接安装分包，本脚本帮你处理好合并与签名。

## 特性

- 🔍 自动识别 **单包** 与 **分包** XAPK
- 📦 **单包**：直接抽取 base APK，**保留开发者原始签名**
- 🧩 **分包**：用 [APKEditor](https://github.com/REAndroid/APKEditor) 合并所有
  `config.*`（ABI / 屏幕密度 / 语言）分包成一个 APK，
  再用 [uber-apk-signer](https://github.com/patrickfav/uber-apk-signer)
  重新签名（v1+v2+v3）并对齐
- ⬇️ 所需的两个 jar 工具 **首次运行自动从 GitHub 下载并缓存**，之后离线可用
- 🚀 可选 `--install` 转换完直接 `adb install` 到设备
- 📄 纯标准库实现，无需 `pip install`

## 依赖

- **Python 3.8+**
- **Java（JRE/JDK）** —— 合并与签名都依赖它
- 首次运行需要联网下载 `APKEditor.jar` 与 `uber-apk-signer.jar`
  （缓存到 `~/.cache/xapk2apk/`）
- 可选：`adb`（仅在使用 `--install` 时需要）

## 安装

```bash
git clone https://github.com/Ccccccccvvm/xapk2apk.git
cd xapk2apk
chmod +x xapk2apk.py
```

## 用法

```bash
# 最简单：转换，输出到 <包名>_<版本>.apk
python3 xapk2apk.py input.xapk

# 指定输出文件名，并覆盖已存在文件
python3 xapk2apk.py input.xapk -o app.apk -f

# 转换完成后直接安装到已连接的设备
python3 xapk2apk.py input.xapk --install
```

转换完成后即可手动安装：

```bash
adb install "tv.example.app_1.2.3.apk"
```

### 命令行参数

| 参数 | 说明 |
| --- | --- |
| `input` | 输入的 `.xapk` 文件（必填） |
| `-o, --output` | 输出 APK 路径（默认 `<包名>_<版本>.apk`） |
| `-f, --force` | 覆盖已存在的输出文件 |
| `--install` | 转换后用 `adb install` 安装到设备 |
| `--tools-dir DIR` | 工具 jar 的存放/查找目录（默认 `~/.cache/xapk2apk/`） |
| `--keep-temp` | 保留中间临时文件（排错用） |

## 工作原理

```
input.xapk (ZIP)
   │
   ├── 单包（只有 base.apk）────────────► 直接抽取，保留原签名 ──► output.apk
   │
   └── 分包（base + config.*.apk）
          │  APKEditor m  (合并代码 + 资源)
          ▼
       merged.apk (未签名)
          │  uber-apk-signer  (zipalign + v1/v2/v3 签名)
          ▼
       output.apk  ──► adb install
```

## 注意事项

- **签名会改变**：合并后的 APK 用的是新生成的 debug 密钥，会以「全新应用」安装。
  如果设备上已经装了应用商店版本（签名不同），需要 **先卸载旧版** 再安装本 APK。
- **OBB 扩展文件**：少数 XAPK 含 `.obb` 资源，无法并入 APK。脚本会提示你另行推送：
  ```bash
  adb push xxx.obb /sdcard/Android/obb/<包名>/
  ```
- 本脚本仅用于个人合法用途（备份、离线安装你有权使用的应用）。请遵守相应应用的授权条款。

## 鸣谢

- [REAndroid/APKEditor](https://github.com/REAndroid/APKEditor) —— 分包合并
- [patrickfav/uber-apk-signer](https://github.com/patrickfav/uber-apk-signer) —— 签名与对齐

## License

MIT
