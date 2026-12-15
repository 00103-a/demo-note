# AI Notes

AI Notes 是本地优先的 Windows 桌面笔记软件，支持多级文件夹、富文本、代码块、本地保存和异常退出后的草稿恢复。安装完成后，可离线创建、编辑和管理笔记。

当前源码基于 V0.1 FINAL-R1，包含更新后的编辑界面。

## 本地运行

需要 Node.js、pnpm。浏览器开发预览使用模拟数据。

```powershell
pnpm install --frozen-lockfile
pnpm dev
```

## 构建 Windows 桌面版

需要 Windows x64、Python 3.14、uv、Rust/MSVC、Windows SDK 和 WebView2。

```powershell
./build.ps1
```

成功后，NSIS 安装程序位于 `src-tauri/target/release/bundle/nsis/`。详见 [用户指南](USER_GUIDE.md)。
