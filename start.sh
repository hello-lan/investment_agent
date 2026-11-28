#!/usr/bin/env bash
set -e

# ============================================================
# Investment Agent 启动脚本
# 用法: ./start.sh [--reload | --no-reload] [--port PORT]
#   不带参数运行时，会先询问是否启用热重载（开发模式）
# ============================================================

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

VENV_DIR="$SCRIPT_DIR/.venv"
RELOAD_FLAG=""
# RELOAD_MODE: 空=未显式指定（无参数时交互询问）, 1=开启, 0=关闭
RELOAD_MODE=""
PORT="${APP_PORT:-8000}"
HAS_ARGS=""
if [[ $# -gt 0 ]]; then
    HAS_ARGS=1
fi

show_help() {
    echo "用法: ./start.sh [--reload | --no-reload] [--port PORT]"
    echo ""
    echo "选项:"
    echo "  --reload      启用 uvicorn 热重载（开发模式，改代码自动重启）"
    echo "  --no-reload   不启用热重载，直接启动（适合正式使用）"
    echo "  --port PORT   指定监听端口（默认 8000，也可用环境变量 APP_PORT）"
    echo "  --help, -h    显示帮助信息"
    echo ""
    echo "不带任何参数运行时会询问是否启用热重载。"
}

# 解析参数
while [[ $# -gt 0 ]]; do
    case "$1" in
        --reload)
            RELOAD_MODE=1
            shift
            ;;
        --no-reload)
            RELOAD_MODE=0
            shift
            ;;
        --port)
            PORT="$2"
            shift 2
            ;;
        --help|-h)
            show_help
            exit 0
            ;;
        *)
            echo "未知参数: $1"
            show_help
            exit 1
            ;;
    esac
done

# ----------------------------------------------------------
# 热重载开关：显式参数优先；无任何参数时交互询问
# ----------------------------------------------------------
if [[ -z "$RELOAD_MODE" ]]; then
    if [[ -n "$HAS_ARGS" ]]; then
        # 传了 --port 等参数但没提重载 → 默认关闭，避免脚本卡在等待输入
        RELOAD_MODE=0
    else
        echo ""
        echo "是否启用热重载（开发模式：修改代码后服务自动重启）？"
        read -r -p "  Y = 启用, N = 不启用 [默认 N]: " RELOAD_CHOICE || RELOAD_CHOICE=""
        case "$RELOAD_CHOICE" in
            [Yy]|[Yy][Ee][Ss]|1|是) RELOAD_MODE=1 ;;
            *) RELOAD_MODE=0 ;;
        esac
        echo ""
    fi
fi
# 只监听代码目录，避免把 data/ 里的数据库、上传文件也纳入监听范围
if [[ "$RELOAD_MODE" == "1" ]]; then
    RELOAD_FLAG="--reload --reload-dir investment_agent"
fi

# ----------------------------------------------------------
# Step 1: 创建/激活虚拟环境
# ----------------------------------------------------------
if [ ! -d "$VENV_DIR" ]; then
    echo "[1/3] 创建虚拟环境..."
    python3 -m venv "$VENV_DIR"
fi

echo "[1/3] 激活虚拟环境..."
source "$VENV_DIR/bin/activate"

# ----------------------------------------------------------
# Step 2: 安装依赖
# ----------------------------------------------------------
echo "[2/3] 安装依赖..."
#pip install -r requirements.txt

# ----------------------------------------------------------
# Step 3: 启动服务
# ----------------------------------------------------------
if [[ "$RELOAD_MODE" == "1" ]]; then
    echo "[3/3] 启动服务（开发模式，热重载已启用） -> http://127.0.0.1:$PORT"
else
    echo "[3/3] 启动服务 -> http://127.0.0.1:$PORT"
fi

uvicorn investment_agent:app \
    --host 0.0.0.0 \
    --port "$PORT" \
    $RELOAD_FLAG
