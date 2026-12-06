# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec：把 Saymore 打包成 onedir 绿色版。

    pyinstaller saymore.spec --clean --noconfirm
    → dist/Saymore/（Saymore.exe + _internal/）

设计:
- Windowed + onedir：无控制台窗口；启动快，模型/LoRA/llama.cpp 就地就绪。
- 运行时资源分成两类：
  1. Python 包内的动态数据（webview JS、sherpa/onnxruntime DLL、OCR 模型、
     opencc 字典、docx/pptx 模板）由 collect_all / 对应 hook 收进 _internal。
  2. 用户可见的大件（llama-cpp/、polish_lora/、silero_vad.onnx、saymore.ico、
     terms.txt）由 build.ps1 复制到 exe 同级目录，见 saymore/paths.py。
- 项目资源只留代码内按包相对路径读取的猫帧 PNG；其余不重复打包。
- 打包后的子进程入口统一是 Saymore.exe __ui-main，见 run_saymore.py / saymore/proc.py。
"""
from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

datas = []
binaries = []
hiddenimports = []


def add_all(package):
    """收一个第三方包的数据、动态库和全部子模块。

    sherpa-onnx / onnxruntime / rapidocr / opencc / webview 都有静态分析看不到的
    动态 import 或数据文件，逐包 collect 比手写 hiddenimports 稳定。
    """
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas.extend(pkg_datas)
    binaries.extend(pkg_binaries)
    hiddenimports.extend(pkg_hidden)


for _pkg in (
    "sherpa_onnx",          # VAD：原生 DLL + Python 包装
    "rapidocr_onnxruntime", # OCR 模型/配置（onnxruntime 由自带 hook 收）
    "opencc",               # 繁简转换字典
    "webview",              # 主界面 WebView2 + JS 桥
    "docx",                 # 提醒导入：Word
    "pptx",                 # 提醒导入：PowerPoint
):
    add_all(_pkg)

# uiautomation 的私有 DLL 放在包内 bin\ 下，按 __file__ 相对路径加载；
# PyInstaller 只看到 ctypes 动态名，不会自动收，必须显式带上。
datas += collect_data_files("uiautomation", includes=["bin/*.dll"])

# 动态生成的 COM 包装（UIAutomation），PyInstaller 静态分析看不到
hiddenimports += [
    "comtypes",
    "comtypes.client",
    "comtypes.gen",
    "comtypes.stream",
]
hiddenimports += collect_submodules("uiautomation")

# pywebview 的 EdgeChromium 后端经 pythonnet 加载 .NET
hiddenimports += ["clr", "pythonnet", "clr_loader", "bottle", "certifi"]

# 项目内资源：猫姿势 PNG（按 saymore/ui/assets 相对路径读取）
datas += [
    ("saymore/ui/assets", "saymore/ui/assets"),
]

a = Analysis(
    ["run_saymore.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # 训练/开发依赖，避免误装到 venv 时被一起抓走
        "torch", "torchvision", "torchaudio", "transformers", "datasets",
        "peft", "accelerate", "bitsandbytes", "safetensors",
        "matplotlib", "jupyter", "IPython", "notebook", "sklearn", "scipy",
        "pandas", "edge_tts", "pypinyin",
        "tests", "unittest",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Saymore",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,           # UPX 压 sherpa/onnxruntime 的原生 DLL 常出问题，关掉
    console=False,       # pythonw 模式：无控制台窗口
    windowed=True,
    icon="saymore.ico",
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Saymore",
)
