"""Answer strictly from supplied evidence with a local Qwen model.

The finance pipeline never talks to a remote model: no API key, no outbound
request. The weights are expected under ``models/qwen-05b`` (or whatever
``ZHIYU_GEN_DIR`` points to) and are loaded once, on first use, so importing
this module stays cheap.
"""

from __future__ import annotations

import os

from .config import GEN_DIR

SYSTEM_PROMPT = "只根据提供的证据回答，不要编造。"

_model = None
_tokenizer = None
_device = None


def _load() -> None:
    """Load tokenizer and weights once; fail with an actionable message."""
    global _model, _tokenizer, _device
    if _model is not None:
        return
    if not GEN_DIR.is_dir():
        raise RuntimeError(
            f"找不到生成模型目录 {GEN_DIR}。请按 README 的“模型准备”下载 "
            "Qwen/Qwen2.5-0.5B-Instruct 到该路径，或设置环境变量 ZHIYU_GEN_DIR 指向已有目录。"
        )
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    _device = os.getenv("ZHIYU_GEN_DEVICE") or ("cuda" if torch.cuda.is_available() else "cpu")
    _tokenizer = AutoTokenizer.from_pretrained(str(GEN_DIR), local_files_only=True,
                                               trust_remote_code=False)
    _model = AutoModelForCausalLM.from_pretrained(
        str(GEN_DIR), local_files_only=True, trust_remote_code=False, use_safetensors=True,
        dtype=torch.float16 if _device == "cuda" else torch.float32,
    ).to(_device).eval()


def generate_local(prompt: str, *, max_new_tokens: int | None = None) -> str:
    """Return the model's answer to a fully-formed, evidence-carrying prompt."""
    _load()
    import torch

    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt}]
    inputs = _tokenizer.apply_chat_template(
        messages, add_generation_prompt=True, tokenize=True, return_dict=True, return_tensors="pt",
        truncation=True, max_length=4096,
    ).to(_device)
    with torch.inference_mode():
        output = _model.generate(**inputs, max_new_tokens=max_new_tokens or 180, do_sample=False)
    return _tokenizer.decode(output[0, inputs.input_ids.shape[1]:], skip_special_tokens=True).strip()
