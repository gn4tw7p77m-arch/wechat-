from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


APP_NAME = "微信风格回复助手"
ROOT = Path(__file__).resolve().parent
DIST_ROOT = ROOT / "dist"
PACKAGE_DIR = DIST_ROOT / APP_NAME
ZIP_PATH = DIST_ROOT / f"{APP_NAME}_便携版.zip"
REQUIREMENTS = ROOT / "requirements.txt"

REQUIRED_IMPORTS = [
    "requests",
    "pyautogui",
    "pyperclip",
    "win32gui",
    "PIL",
    "rapidocr_onnxruntime",
    "onnxruntime",
    "cv2",
    "xlrd",
]

COLLECT_ALL_PACKAGES = [
    "rapidocr_onnxruntime",
    "onnxruntime",
    "cv2",
    "pyautogui",
    "pyscreeze",
    "pyperclip",
    "PIL",
    "pygetwindow",
    "mouseinfo",
    "pymsgbox",
    "pyclipper",
    "shapely",
    "xlrd",
]


README_TEXT = """微信风格回复助手 - 便携版使用说明

一、怎么启动
1. 先解压整个文件夹，不要只把 exe 单独拖出来。
2. 双击“启动.bat”，或进入文件夹双击“微信风格回复助手.exe”。
3. 打开微信电脑版，点进某一个具体聊天窗口。
4. 程序会自动贴在微信右侧；如果没有贴过去，先点一下微信聊天窗口，再点程序里的“识别当前聊天”。

二、首次配置 API Key
1. 点击程序右上角“设置”。
2. 在“文本生成接口”里选择自己的模型接口，例如智谱、DeepSeek、通义千问、豆包、Kimi、硅基流动或自定义 HTTP。
3. 填入自己的 API Key、Base URL 和模型名。
4. 如果选择自定义 HTTP，请按接口文档填写 Header JSON、Body JSON 和返回文本路径。
5. 点“保存”后即可使用。

三、基本使用
1. 手动模式：点“识别当前聊天”，程序会 OCR 当前聊天内容，并调用你配置的文本生成接口生成 3 条候选回复。
2. 每条候选右侧有“改”和“发”：
   - 点“改”：先修改这条候选。
   - 点“发”：直接发送这一条，并把最终发送内容写入长期记忆。
3. 下方手动输入框也可以自己写回复，点发送后同样会写入长期记忆。
4. “重新生成回复”会基于当前识别到的上下文重新生成。

四、三个开关
1. 训练模式：持续识别当前聊天，只学习你真实发出的回复，不自动发送。
2. 自动：切换聊天或聊天变化后自动识别并生成候选，但不自动发送。
3. 全托管：自动识别、生成、审核上下文后，只发送最适合的一条。建议 OCR 稳定后再打开。

五、导入聊天记录训练
本便携包不内置打包者的聊天训练数据。收件人需要自己导入聊天记录训练。

1. 准备 txt 文本，推荐格式：
   A: 对方说的话
   B: 你希望程序学习的回复
   A: 对方下一句
   B: 你的下一句
2. 一个 txt 可以放一段或多段聊天。
3. 多个 txt 放进一个文件夹。
4. 右键文件夹，选择“发送到 > 压缩(zipped)文件夹”，得到 zip。
5. 在程序“设置”里点击“导入聊天记录训练包”，选择 zip。
6. 程序会保存完整上下文和真实回复，用于后续相似场景检索。

六、记忆保存位置
设置和长期记忆保存在当前电脑：
%APPDATA%\\WeChatStyleReplyAssistant\\

七、常见问题
1. 没生成回复：先确认微信聊天窗口已打开，并且设置里 API Key、Base URL、模型名已填写。
2. OCR 识别不准：把微信窗口放大一些，聊天区域尽量无遮挡，再点“识别当前聊天”。
3. 全托管不建议一开始就开：先用手动模式确认识别和回复都稳定，再开自动或全托管。
"""


README_TEXT = """微信风格回复助手 - 便携版使用说明

一、怎么启动
1. 先解压整个“微信风格回复助手”文件夹，不要只把 exe 单独拖出来。
2. 双击“启动.bat”，或进入文件夹双击“微信风格回复助手.exe”。
3. 打开微信电脑版，点进一个具体聊天窗口。
4. 程序会自动贴在微信右侧；如果没有贴过去，先点一下微信聊天窗口，再点程序里的“识别当前聊天”。

二、首次配置 API Key
1. 点击程序右上角“设置”。
2. 在“文本接口配置”里选择模型公司，例如 DeepSeek、Zhipu、通义千问、豆包、Kimi、硅基流动等。
3. 只需要填写自己的 API Key。Base URL 和模型名会根据模型公司自动填好，普通用户不用修改。
4. 只有选择“自定义 HTTP”或模型接口临时变更时，才需要手动修改 Base URL、模型名、Header、Body 和返回路径。
5. 点击“保存”后即可使用。

三、基础使用
1. 手动模式：点“识别当前聊天”，程序会 OCR 当前聊天内容，并调用你配置的文本生成接口生成 3 条候选回复。
2. 每条候选右侧有“改”和“发”：
   - 点“改”：先修改这条候选。
   - 点“发”：直接发送这一条，并把最终发送内容写入长期记忆。
3. 下方手动输入框也可以自己写回复，点击发送后同样会写入长期记忆。
4. “重新生成回复”会基于当前识别到的上下文重新生成。

四、三个开关
1. 训练模式：持续识别当前聊天，只学习你真实发出的回复，不会自动发送消息。
2. 自动：切换聊天或聊天变化后自动识别并生成候选，但不自动发送。
3. 全托管：自动识别、生成、审核上下文后，只发送最适合的一条。全托管发送不写入记忆，建议 OCR 稳定后再打开。

五、导入聊天记录训练
1. 推荐按 A/B 对话格式整理：
   A: 对方说的话
   B: 你希望程序学习的回复
   A: 对方下一句
   B: 你的下一句
2. 支持 zip、txt、md、csv、tsv、json、docx、xlsx、xls、html 等格式。
3. 多个文件可以放进一个文件夹，再压缩成 zip。
4. 在程序“设置”里点击“导入聊天记录训练包”，选择文件或 zip。
5. 程序会保存 B 方回复前 5-8 轮完整上下文和真实回复，用于后续相似场景检索。

六、记忆保存位置
便携版的设置和长期记忆保存在程序文件夹里的 user_data 目录。
这个目录不会随便携包预置给客户，客户首次打开后会自动创建。

七、常见问题
1. 没生成回复：先确认微信聊天窗口已打开，并且设置里已经选择模型公司、填写 API Key。
2. OCR 识别不准：把微信窗口放大一些，聊天区域尽量无遮挡，再点“识别当前聊天”。
3. 全托管不建议一开始就开：先用手动模式确认识别和回复都稳定，再开自动或全托管。
4. 换电脑后不用装 Python、OCR 或表格依赖；便携包已内置运行环境。
"""


def main() -> None:
    if not _pyinstaller_available():
        print("未检测到 PyInstaller，正在安装...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pyinstaller"])

    _install_runtime_requirements()
    _verify_runtime_requirements()

    if PACKAGE_DIR.exists():
        shutil.rmtree(PACKAGE_DIR)
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        APP_NAME,
        "--hidden-import",
        "win32timezone",
    ]
    for package in COLLECT_ALL_PACKAGES:
        cmd.extend(["--collect-all", package])
    cmd.append(str(ROOT / "main.py"))

    subprocess.check_call(cmd, cwd=ROOT)

    (PACKAGE_DIR / "使用说明.txt").write_text(README_TEXT, encoding="utf-8-sig")
    (PACKAGE_DIR / "启动.bat").write_text(
        '@echo off\r\ncd /d "%~dp0"\r\nstart "" "微信风格回复助手.exe"\r\n',
        encoding="gbk",
    )
    (PACKAGE_DIR / "便携包自检.bat").write_text(
        '@echo off\r\n'
        'cd /d "%~dp0"\r\n'
        '"微信风格回复助手.exe" --self-check\r\n'
        'start "" "自检报告.txt"\r\n',
        encoding="gbk",
    )
    (PACKAGE_DIR / "接口检测.bat").write_text(
        '@echo off\r\n'
        'cd /d "%~dp0"\r\n'
        '"微信风格回复助手.exe" --api-check\r\n'
        'start "" "接口检测报告.txt"\r\n',
        encoding="gbk",
    )
    _write_ocr_check_note()
    _write_clean_marker()
    shutil.make_archive(str(ZIP_PATH.with_suffix("")), "zip", DIST_ROOT, APP_NAME)
    print(f"打包完成：{PACKAGE_DIR}")
    print(f"便携压缩包：{ZIP_PATH}")


def _write_clean_marker() -> None:
    marker = PACKAGE_DIR / "重要说明_首次打开先填APIKey.txt"
    marker.write_text(
        "这个便携包不包含打包者本机的 API Key、设置、聊天记忆或训练数据。\n"
        "首次打开后，请在右上角“设置”里选择模型公司，并填写自己的 API Key。\n"
        "Base URL 和模型名会自动填入默认值，普通用户不用修改。\n"
        "如需风格训练，请在设置中导入自己的聊天记录训练包。\n",
        encoding="utf-8-sig",
    )


def _write_ocr_check_note() -> None:
    note = PACKAGE_DIR / "OCR识别失败排查.txt"
    note.write_text(
        "OCR 不需要 API Key。API Key 只用于生成回复。\n"
        "如果换电脑后 OCR 识别失败，请优先检查：\n"
        "1. 必须解压整个便携版文件夹后运行，不要只单独复制 exe。\n"
        "2. 微信窗口不能最小化，聊天区域要露出来。\n"
        "3. Windows 安全软件不要拦截截图权限或剪贴板权限。\n"
        "4. 程序目录下的 _internal 文件夹不能删除；里面包含 RapidOCR、ONNXRuntime、OpenCV 和 OCR 模型。\n"
        "5. 如果状态栏提示缺少 pyautogui 或 RapidOCR，说明便携包不完整，请重新使用 build_release.py 打包。\n",
        encoding="utf-8-sig",
    )


def _install_runtime_requirements() -> None:
    if REQUIREMENTS.exists():
        print("正在安装/补齐运行依赖...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-r", str(REQUIREMENTS)])


def _verify_runtime_requirements() -> None:
    missing: list[str] = []
    for module_name in REQUIRED_IMPORTS:
        try:
            __import__(module_name)
        except Exception as exc:
            missing.append(f"{module_name}: {exc}")
    if missing:
        joined = "\n".join(missing)
        raise RuntimeError(f"打包前依赖校验失败，便携包会不可用：\n{joined}")


def _pyinstaller_available() -> bool:
    try:
        subprocess.check_call(
            [sys.executable, "-m", "PyInstaller", "--version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False


if __name__ == "__main__":
    main()
