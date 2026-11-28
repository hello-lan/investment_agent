@echo off
setlocal EnableDelayedExpansion

REM ============================================================
REM Investment Agent 启动脚本 (Windows)
REM 用法: start.bat [--reload | --no-reload] [--port PORT]
REM   不带参数运行时，会先询问是否启用热重载（开发模式）
REM ============================================================

chcp 65001 >nul 2>&1
cd /d "%~dp0"

set "VENV_DIR=%~dp0.venv"
set "RELOAD_FLAG="
REM RELOAD_MODE: 空=未显式指定（无参数时交互询问）, 1=开启, 0=关闭
set "RELOAD_MODE="
set "PORT=8000"
set "HAS_ARGS="
if defined APP_PORT set "PORT=%APP_PORT%"
if not "%~1"=="" set "HAS_ARGS=1"

REM 解析参数
:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="--reload" (
    set "RELOAD_MODE=1"
    shift
    goto parse_args
)
if /i "%~1"=="--no-reload" (
    set "RELOAD_MODE=0"
    shift
    goto parse_args
)
if /i "%~1"=="--port" (
    if "%~2"=="" (
        echo 错误: --port 需要指定端口号
        exit /b 1
    )
    set "PORT=%~2"
    shift
    shift
    goto parse_args
)
if /i "%~1"=="--help" goto show_help
if /i "%~1"=="-h" goto show_help
echo 未知参数: %~1
echo 用法: start.bat [--reload ^| --no-reload] [--port PORT]
exit /b 1

:show_help
echo 用法: start.bat [--reload ^| --no-reload] [--port PORT]
echo.
echo 选项:
echo   --reload      启用 uvicorn 热重载（开发模式，改代码自动重启）
echo   --no-reload   不启用热重载，直接启动（适合正式使用）
echo   --port PORT   指定监听端口（默认 8000，也可用环境变量 APP_PORT）
echo   --help, -h    显示帮助信息
echo.
echo 不带任何参数运行时会询问是否启用热重载。
exit /b 0

:args_done

REM ----------------------------------------------------------
REM 热重载开关：显式参数优先；无任何参数时交互询问
REM ----------------------------------------------------------
if not defined RELOAD_MODE (
    if defined HAS_ARGS (
        REM 传了 --port 等参数但没提重载 → 默认关闭，避免脚本卡在等待输入
        set "RELOAD_MODE=0"
    ) else (
        echo.
        echo 是否启用热重载（开发模式：修改代码后服务自动重启）？
        set /p "RELOAD_CHOICE=  Y = 启用, N = 不启用 [默认 N]: "
        if /i "!RELOAD_CHOICE!"=="Y"   set "RELOAD_MODE=1"
        if /i "!RELOAD_CHOICE!"=="YES" set "RELOAD_MODE=1"
        if /i "!RELOAD_CHOICE!"=="1"   set "RELOAD_MODE=1"
        if /i "!RELOAD_CHOICE!"=="是"  set "RELOAD_MODE=1"
        if not defined RELOAD_MODE set "RELOAD_MODE=0"
        echo.
    )
)
REM 只监听代码目录，避免把 data/ 里的数据库、上传文件也纳入监听范围
if "!RELOAD_MODE!"=="1" set "RELOAD_FLAG=--reload --reload-dir investment_agent"

REM ----------------------------------------------------------
REM Step 1: 创建/激活虚拟环境
REM ----------------------------------------------------------
if not exist "%VENV_DIR%\Scripts\activate.bat" (
    echo [1/3] 创建虚拟环境...
    where python >nul 2>&1
    if errorlevel 1 (
        echo 错误: 未找到 python，请先安装 Python 3 并加入 PATH
        exit /b 1
    )
    python -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo 错误: 创建虚拟环境失败
        exit /b 1
    )
)

echo [1/3] 激活虚拟环境...
call "%VENV_DIR%\Scripts\activate.bat"

REM ----------------------------------------------------------
REM Step 2: 安装依赖
REM ----------------------------------------------------------
echo [2/3] 安装依赖...
REM pip install -r requirements.txt

REM ----------------------------------------------------------
REM Step 3: 启动服务
REM ----------------------------------------------------------
if "!RELOAD_MODE!"=="1" (
    echo [3/3] 启动服务（开发模式，热重载已启用^） -^> http://127.0.0.1:!PORT!
) else (
    echo [3/3] 启动服务 -^> http://127.0.0.1:!PORT!
)

uvicorn investment_agent:app --host 0.0.0.0 --port !PORT! !RELOAD_FLAG!
