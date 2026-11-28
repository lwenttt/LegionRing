# -*- mode: python ; coding: utf-8 -*-
"""LegionRing 打包脚本（手工维护，不是 PyInstaller 自动生成的）。

与默认流程的唯一区别：在 COLLECT 之前把用不到的 Qt 载荷直接剔出清单，
让产物"出生就是最终体积"，不需要打包完再回头删文件。

被剔除的载荷（合计约 47MB，程序从不使用，删除不影响功能）：
    PySide6\\translations\\*            不加载 Qt 翻译
    PySide6\\plugins\\imageformats\\*   不读取外部图片
    PySide6\\plugins\\iconengines\\*    不读取外部图标（圆环由 QPainter 直接绘制）
    PySide6\\opengl32sw.dll            纯软件 OpenGL 回退（只用光栅绘制，从不建 GL context）
    PySide6\\Qt6Qml/Quick/QmlModels/Pdf/OpenGL.dll
                                       QML、PDF 与 OpenGL 运行时，本程序一个都不用

注意：改这个文件后要重新构建；isTrimmed 的匹配是大小写无关的子串匹配，
名字里带这些路径的条目一律不进入产物。
"""

import os

PROJECT_DIR = os.path.abspath(os.path.join(SPECPATH, os.pardir))

TRIM_FILE_NAMES = (
    "pyside6\\opengl32sw.dll",
    # Qt 的 Qml / Quick / Pdf / OpenGL 运行时多出约 19.8MB（Qt6Quick 6.4MB、Qt6Pdf 5.5MB、
    # Qt6Qml 5.2MB、Qt6OpenGL 1.9MB、Qt6QmlModels 0.76MB）。程序只用 Core/Gui/Widgets，
    # 圆环由 QPainter 光栅绘制，从不建 GL context 也不跑 QML；这几个 DLL 是 PyInstaller
    # 顺着 QtWidgets.pyd 的二进制依赖拉进来的，excludes 管不住，只能在这里剔。
    "pyside6\\qt6qml.dll",
    "pyside6\\qt6quick.dll",
    "pyside6\\qt6qmlmodels.dll",
    "pyside6\\qt6pdf.dll",
    "pyside6\\qt6opengl.dll",
)

TRIM_PATH_PARTS = (
    "pyside6\\translations\\",
    "pyside6\\plugins\\imageformats\\",
    "pyside6\\plugins\\iconengines\\",
)

# 判断某个产物条目是否要剔除
def isTrimmed(destName):
    """按目标相对路径判断是否属于用不到的载荷。"""
    lowered = str(destName).lower().replace("/", "\\")
    if lowered in TRIM_FILE_NAMES:
        return True
    return any(part in lowered for part in TRIM_PATH_PARTS)


a = Analysis(
    [os.path.join(PROJECT_DIR, "app.py")],
    pathex=[PROJECT_DIR],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter", "_tkinter", "numpy", "pandas", "PIL", "lxml", "onnxruntime",
        "pymupdf", "cv2",
        "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick",
        "PySide6.QtQuickWidgets", "PySide6.QtQuick3D",
        "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
        "PySide6.QtSpatialAudio", "PySide6.QtTextToSpeech",
        "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebEngineQuick", "PySide6.QtWebChannel",
        "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtOpenGL",
        "PySide6.QtOpenGLWidgets", "PySide6.QtPrintSupport",
        "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtPdf",
        "PySide6.QtPdfWidgets", "PySide6.QtSvg", "PySide6.QtSvgWidgets",
        "PySide6.QtXml", "PySide6.QtDBus", "PySide6.QtConcurrent",
        "PySide6.QtUiTools", "PySide6.QtDesigner", "PySide6.QtHelp",
        "PySide6.QtRemoteObjects", "PySide6.QtScxml", "PySide6.QtSensors",
        "PySide6.QtSerialPort", "PySide6.QtStateMachine",
        "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.Qt3DInput",
        "PySide6.Qt3DAnimation", "PySide6.Qt3DExtras",
    ],
    noarchive=False,
    optimize=0,
)

# 剔掉用不到的 Qt 载荷：datas 里是 .qm 翻译，binaries 里是插件 dll 与 opengl32sw.dll
a.datas = [entry for entry in a.datas if not isTrimmed(entry[0])]
a.binaries = [entry for entry in a.binaries if not isTrimmed(entry[0])]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="LegionRing",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=os.path.join(PROJECT_DIR, "build", "version_info.txt"),
    uac_admin=True,
    icon=[os.path.join(PROJECT_DIR, "build", "LegionRing.ico")],
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="LegionRing",
)
