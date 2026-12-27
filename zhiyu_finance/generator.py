"""Answer strictly from supplied evidence with a local Qwen model.

This local backend never makes a remote model request.
The weights are expected under ``models/qwen-05b`` (or whatever
``ZHIYU_GEN_DIR`` points to) and are loaded once, on first use, so importing
this module stays cheap.
"""

from __future__ import annotations

import os
from time import perf_counter

from .config import GEN_DIR
from .meta.trace import active, emit

SYSTEM_PROMPT = "只根据提供的证据回答，不要编造。"

MAX_PROMPT_TOKENS = 4096
_model = None
_tokenizer = None
_device = None


class LocalModelError(RuntimeError):
    """A local model directory is missing or its files cannot be loaded."""


class PromptTooLong(ValueError):
    """The complete evidence and question do not fit the generation budget."""


def _load() -> None:
    """Load tokenizer and weights once; fail with an actionable message."""
    global _model, _tokenizer, _device
    if _model is not None:
        return
    if not GEN_DIR.is_dir():
        raise LocalModelError(
            f"找不到生成模型目录 {GEN_DIR}。请按 README 的“模型准备”下载 "
            "Qwen/Qwen2.5-0.5B-Instruct 到该路径，或设置环境变量 ZHIYU_GEN_DIR 指向已有目录。"
        )
    try:
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
    except (ImportError, OSError, RuntimeError) as exc:
        raise LocalModelError(
            "无法加载生成模型依赖，请检查当前 Python 环境及 config/requirements-models.txt。"
        ) from exc

    device = os.getenv("ZHIYU_GEN_DEVICE") or ("cuda" if torch.cuda.is_available() else "cpu")
    if device.startswith("cuda") and not torch.cuda.is_available():
        raise LocalModelError("CUDA 不可用，请检查 PyTorch 和显卡驱动，或设置 ZHIYU_GEN_DEVICE=cpu。")
    try:
        directory = str(GEN_DIR.resolve())
        tokenizer = AutoTokenizer.from_pretrained(
            directory, local_files_only=True, trust_remote_code=False,
        )
        model = AutoModelForCausalLM.from_pretrained(
            directory, local_files_only=True, trust_remote_code=False, use_safetensors=True,
            dtype=torch.float16 if device.startswith("cuda") else torch.float32,
        )
    except (OSError, ValueError, RuntimeError, TypeError, ImportError, KeyError, AttributeError) as exc:
        raise LocalModelError(
            f"无法加载生成模型（{GEN_DIR}）。请检查 ZHIYU_GEN_DIR、safetensors 权重和模型依赖。"
        ) from exc
    try:
        model = model.to(device).eval()
    except (AssertionError, RuntimeError, ValueError, TypeError) as exc:
        raise LocalModelError("生成模型无法加载到指定设备，请检查可用内存和 ZHIYU_GEN_DEVICE，可尝试 cpu。") from exc
    _tokenizer, _device, _model = tokenizer, device, model


def _trace_text(text: str, token: str = "") -> str:
    """Never retain an echoed credential in otherwise valid message content."""
    for secret in (token, os.getenv("ZHIYU_CHAT_API_KEY", "").strip(),
                   os.getenv("JIN10_MCP_TOKEN", "").strip()):
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return text


def _token_stats(tokens, budget: int) -> tuple[int | None, str]:
    # Decoding strips special tokens, so text length cannot distinguish EOS from a cutoff.
    count = None
    try:
        count = len(tokens)
        eos = _model.generation_config.eos_token_id
        if count and int(tokens[-1]) in (eos if isinstance(eos, (list, tuple)) else [eos]):
            return count, "stop"
        return count, "length" if count >= budget else "unknown"
    except Exception:
        # A custom runtime can return a different tensor or configuration shape.
        return count, "unknown"


def generate_local(prompt: str, *, max_new_tokens: int | None = None) -> str:
    """Return the model's answer to a fully-formed, evidence-carrying prompt."""
    budget = max_new_tokens or 180
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt}]
    if not active():
        return _generate(messages, budget)[0].strip()
    emit("model_input", backend="local", model="local", max_new_tokens=budget,
         messages=[{"role": m["role"], "content": _trace_text(m["content"])} for m in messages])
    start = perf_counter()
    try:
        raw, tokens, input_tokens = _generate(messages, budget)
    except Exception as exc:
        kind = ("context_limit" if isinstance(exc, PromptTooLong) else
                "model_unavailable" if isinstance(exc, LocalModelError) else "generation_error")
        emit("model_error", backend="local", failure_kind=kind, latency_ms=(perf_counter() - start) * 1000)
        raise
    latency = (perf_counter() - start) * 1000
    count, finish = _token_stats(tokens, budget)
    emit("model_output", backend="local", model=_trace_text(type(_model).__name__), raw=_trace_text(raw),
         input_tokens=input_tokens, output_tokens=count, finish_reason=finish,
         latency_ms=latency)
    return raw.strip()


def _generate(messages, output_budget):
    _load()
    import torch

    try:
        inputs = _tokenizer.apply_chat_template(
            messages, add_generation_prompt=True, tokenize=True, return_dict=True, return_tensors="pt",
            truncation=False,
        )
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise LocalModelError("生成模型需要兼容的指令对话模板，请检查 tokenizer_config.json 和 chat_template。") from exc
    context_size = getattr(_model.config, "max_position_embeddings", None)
    prompt_budget = MAX_PROMPT_TOKENS
    if context_size:
        prompt_budget = min(prompt_budget, context_size - output_budget)
    if inputs.input_ids.shape[1] > prompt_budget:
        raise PromptTooLong("问题和检索证据超出本地模型的输入上限，请缩小提问范围。")
    inputs = inputs.to(_device)
    with torch.inference_mode():
        output = _model.generate(**inputs, max_new_tokens=output_budget, do_sample=False)
    tokens = output[0, inputs.input_ids.shape[1]:]
    return _tokenizer.decode(tokens, skip_special_tokens=True), tokens, inputs.input_ids.shape[1]
