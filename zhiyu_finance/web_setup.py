"""Interactive loopback launcher. Never store secrets or change the user's .env."""
import argparse
import getpass
from importlib.util import find_spec
import os
from pathlib import Path
import sys
import warnings


class SetupError(Exception):
    pass


DEFAULTS = (
    ("GEN_DIR", "qwen-05b", "Qwen/Qwen2.5-0.5B-Instruct"),
    ("EMBED_DIR", "multilingual-minilm", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"),
)
LOCAL_MODULES = ("torch", "transformers", "sentence_transformers", "huggingface_hub")


def missing_defaults(config):
    return [(repo, config.ROOT / "models" / folder) for _, folder, repo in DEFAULTS
            if not (config.ROOT / "models" / folder).exists()]


def install_defaults(config):
    require_modules(LOCAL_MODULES, "web,local-models")
    for repo, path in missing_defaults(config):
        try:
            download(repo, path)
        except Exception:
            raise SetupError(f"{repo} 下载失败。请检查网络、磁盘空间和目录权限，或选择已有目录。") from None


def require_modules(names, extras):
    missing = [name for name in names if find_spec(name) is None]
    if missing:
        raise SetupError(f'缺少 {", ".join(missing)}。在仓库根目录运行 python -m pip install ".[{extras}]"')


def check_python():
    if sys.version_info[:2] != (3, 12):
        raise SetupError("请使用 Python 3.12，并先激活安装了 Web 依赖的虚拟环境。")
    require_modules(("dotenv", "fastapi", "uvicorn", "numpy", "httpx", "langgraph",
                     "pydantic", "cryptography"), "web")


def download(repo, path):
    from huggingface_hub import snapshot_download
    from tempfile import TemporaryDirectory

    path.parent.mkdir(parents=True, exist_ok=True)
    # Publish only a complete directory. Never overlay an existing model.
    with TemporaryDirectory(dir=path.parent) as tmp:
        snapshot_download(repo_id=repo, local_dir=tmp, token=False,
                          allow_patterns=["*.json", "*.txt", "*.safetensors", "*.model", "*.jinja"])
        required = ("model.safetensors", "config.json", "tokenizer.json")
        if not all((Path(tmp) / name).is_file() for name in required) or path.exists():
            raise SetupError("模型下载不完整或目标目录已存在，请检查后重试。")
        Path(tmp).rename(path)


def configure_local(config, custom):
    require_modules(LOCAL_MODULES, "web,local-models")
    missing = [] if custom else missing_defaults(config)
    for key, folder, repo in DEFAULTS:
        if custom:
            current = getattr(config, key)
            raw = input(f"{key} 本地目录，回车使用 {current}：").strip().strip('"')
            path = Path(raw).expanduser() if raw else current
        else:
            path = config.ROOT / "models" / folder
        # The CLI runs before importing the inference modules which bind these paths.
        setattr(config, key, path.resolve())
        print(key, path.resolve())
    if missing:
        for repo, path in missing:
            print(f"将从 Hugging Face 下载 {repo} 到 {path}")
        if input("权重可能占用数 GB 空间和网络流量。输入 DOWNLOAD 确认下载，回车取消：").strip() != "DOWNLOAD":
            raise SetupError("已取消，未下载。可重新启动并选择只读模式。")
        install_defaults(config)


def configure_api():
    from .compatible import ChatEndpoint
    from .generator import LocalModelError

    previous = os.getenv("ZHIYU_CHAT_BASE_URL", "").strip().rstrip("/")
    url = input("兼容 API 基址（含 /v1，不含 /chat/completions；回车用环境配置）：").strip().rstrip("/")
    url = url or previous
    if url.endswith("/chat/completions"):
        raise SetupError("只填基址，例如 http://127.0.0.1:11434/v1 。")
    name = input("模型 ID（回车用环境配置）：").strip() or os.getenv("ZHIYU_CHAT_MODEL", "").strip()
    try:
        address, remote = ChatEndpoint.validate_address(url, name)
    except LocalModelError:
        raise SetupError("请填写模型 ID 和无凭据、无参数的基址。仅回环地址可使用 HTTP，外部服务必须使用 HTTPS。") from None
    print("模型服务主机：", address.host)
    if remote:
        print("外部服务将接收开放问题和召回的新闻证据，请确认你有权发送。")
    print("启动自检会发送一次合成测试请求，服务商可能计费。")
    if input("输入 YES 同意调用，回车取消：").strip() != "YES":
        raise SetupError("已取消，未调用模型服务。")
    # Never forward a key configured for a different server.
    key = os.getenv("ZHIYU_CHAT_API_KEY", "").strip() if url == previous else ""
    if not key:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = getpass.getpass("API Key（隐藏输入，本地免密服务可回车）：").strip()
    os.environ.update(ZHIYU_CHAT_BASE_URL=url, ZHIYU_CHAT_MODEL=name,
                      ZHIYU_ALLOW_REMOTE_MODEL="1" if remote else "0", ZHIYU_CHAT_API_KEY=key)


def launch():
    check_python()
    from . import config

    print("知域金融 · 仅本机使用，本次选择不会写入配置文件")
    print("1 本地快照（默认，无模型）   2 默认 Qwen2.5-0.5B-Instruct + 多语言 MiniLM")
    print("3 自有本地模型目录           4 OpenAI 兼容服务（本机或外部 API）   5 离线演示")
    choice = input("选择模式 [1]：").strip() or "1"
    mode = {"1": "snapshot", "2": "local", "3": "local", "4": "compatible", "5": "demo"}.get(choice)
    if not mode:
        raise SetupError("请重新运行并输入 1 至 5。")
    if mode == "local":
        configure_local(config, choice == "3")
    if mode == "compatible":
        configure_api()
    os.environ.update(ZHIYU_WEB_MODE=mode, ZHIYU_WEB_BIND="127.0.0.1")
    os.environ.setdefault("ZHIYU_WEB_SYNC", "1")
    from .doctor import diagnose
    from . import web

    managed = os.environ["ZHIYU_WEB_SYNC"] == "1" and config.SOURCE_DB.resolve() != config.DEMO_DB.resolve()
    for check in diagnose(mode, True, config.SOURCE_DB):
        if check["ok"]:
            continue
        if check["item"] == "database" and managed and mode != "demo":
            try:
                web.Service(mode, config.SOURCE_DB).status(allow_empty=True)
            except Exception:
                raise SetupError("无法读取新闻库，请检查 ZHIYU_SOURCE_DB 和文件权限。") from None
            print("新闻库为空，请在「数据概览」中同步或导入新闻。")
        else:
            raise SetupError(check["message"] + " 请运行 python -m zhiyu_finance.doctor --web --mode " + mode)
    probe = mode in ("local", "compatible")
    if probe:
        print("正在进行模型推理自检，初次加载可能需要几分钟。", flush=True)
    else:
        print("请在服务启动后打开 http://127.0.0.1:8000")
    web.main(probe=probe)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        launch()
        return 0
    except SetupError as exc:
        print(exc, file=sys.stderr)
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        print("已取消。请在交互式终端运行向导。", file=sys.stderr)
    except Exception:
        # Neither provider responses nor secrets should appear in support logs.
        if os.getenv("ZHIYU_WEB_MODE") == "compatible":
            print("兼容服务自检失败。请检查服务进程、地址、模型 ID、密钥、额度和网络。", file=sys.stderr)
        else:
            print("启动失败。请检查 Web 依赖、模型文件与对话模板、设备内存及数据库权限。可改用快照模式。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
