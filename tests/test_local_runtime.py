"""Exercise local model loading and index invalidation without installing ML packages."""
from datetime import date
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from demo.build_demo_db import build
from zhiyu_finance import finance_rag, generator


class LocalRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.directory = self.root / "local-model"
        self.directory.mkdir()
        self.rag = finance_rag.FinanceRag(self.root / "source.db", self.root / "index.db")
        self.enterContext(patch.object(finance_rag, "EMBED_DIR", self.directory))
        self.enterContext(patch.multiple(generator, GEN_DIR=self.directory,
                                         _model=None, _tokenizer=None, _device=None))

    def test_encoder_uses_only_local_weights_and_fast_tokenizer(self):
        package = Mock()
        encoder = package.SentenceTransformer.return_value
        encoder.tokenizer.is_fast = False
        with (patch.dict(sys.modules, {"sentence_transformers": package}),
              patch.dict(os.environ, ZHIYU_EMBED_DEVICE="cpu")):
            with self.assertRaisesRegex(generator.LocalModelError, "offset_mapping"):
                _ = self.rag.encoder
            encoder.tokenizer.is_fast = True
            self.assertIs(self.rag.encoder, encoder)
        package.SentenceTransformer.assert_called_with(
            str(self.directory.resolve()), local_files_only=True, trust_remote_code=False, device="cpu")

    def test_encoder_change_invalidates_cached_encoder_and_persistent_vectors(self):
        build(date(2026, 11, 30), self.rag.source)
        weights = self.directory / "model.safetensors"
        weights.write_bytes(b"first")
        with patch.object(self.rag, "update_chunks", return_value=13) as update:
            self.rag.refresh()
            self.rag.__dict__["encoder"] = object()
            (self.directory / ".cache").mkdir()
            (self.directory / ".cache" / "download.json").write_bytes(b"{}")
            self.rag.refresh()
            self.assertEqual(update.call_count, 1)
            weights.write_bytes(b"second")
            self.rag.refresh()
            self.assertNotIn("encoder", self.rag.__dict__)
            self.assertEqual(update.call_count, 2)
            self.assertTrue(update.call_args.args[2])
            pooling = self.directory / "1_Pooling"
            pooling.mkdir()
            (pooling / "config.json").write_bytes(b"{}")
            self.rag.refresh()
            self.assertEqual(update.call_count, 3)
            self.assertTrue(update.call_args.args[2])
        other = self.root / "other-model"
        other.mkdir()
        restarted = finance_rag.FinanceRag(self.rag.source, self.rag.index)
        with (patch.object(finance_rag, "EMBED_DIR", other),
              patch.object(restarted, "update_chunks", return_value=13) as update):
            restarted.refresh()
            update.assert_called_once()
            self.assertTrue(update.call_args.args[2])

    def test_generator_cpu_offline_and_incompatible_chat_template(self):
        torch, transformers = Mock(), Mock()
        torch.cuda.is_available.return_value = False
        tokenizer = transformers.AutoTokenizer.from_pretrained.return_value
        tokenizer.apply_chat_template.side_effect = ValueError("missing template")
        with (patch.dict(sys.modules, {"torch": torch, "transformers": transformers}),
              patch.dict(os.environ, ZHIYU_GEN_DEVICE="")):
            with self.assertRaisesRegex(generator.LocalModelError, "chat_template"):
                generator.generate_local("测试")
        directory = str(self.directory.resolve())
        transformers.AutoTokenizer.from_pretrained.assert_called_once_with(
            directory, local_files_only=True, trust_remote_code=False)
        load = transformers.AutoModelForCausalLM.from_pretrained
        load.assert_called_once_with(directory, local_files_only=True, trust_remote_code=False,
                                     use_safetensors=True, dtype=torch.float32)
        load.return_value.to.assert_called_once_with("cpu")

    def test_unavailable_gpu_suggests_cpu_before_loading_weights(self):
        torch, transformers = Mock(), Mock()
        torch.cuda.is_available.return_value = False
        with (patch.dict(sys.modules, {"torch": torch, "transformers": transformers}),
              patch.dict(os.environ, ZHIYU_GEN_DEVICE="cuda:0")):
            with self.assertRaisesRegex(generator.LocalModelError, "ZHIYU_GEN_DEVICE=cpu"):
                generator._load()
        transformers.AutoModelForCausalLM.from_pretrained.assert_not_called()
