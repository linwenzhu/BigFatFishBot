"""Observe the pinned MaiBot native reply completion in a dedicated lab process."""

import json
import logging
import os
import sys
from importlib.abc import MetaPathFinder
from importlib.machinery import PathFinder
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import time_ns

MODULE = "src.maisaka.builtin_tool.reply"
receipt = os.environ.get("BFF_D11_MAI_RECEIPT")
log = logging.getLogger(__name__)


class CompletionLoader:
    def __init__(self, loader):
        self.loader = loader

    def create_module(self, spec):
        return self.loader.create_module(spec)

    def exec_module(self, module):
        self.loader.exec_module(module)
        execute = module.execute_reply

        async def observed(tool_ctx, *args, **kwargs):
            result = await execute(tool_ctx, *args, **kwargs)
            if tool_ctx.runtime.chat_stream.platform != "bot_console":
                return result
            path = Path(receipt)
            provisional = None
            try:
                with NamedTemporaryFile(
                    "w", encoding="utf-8", dir=path.parent, prefix=".receipt-", delete=False
                ) as handle:
                    provisional = Path(handle.name)
                    json.dump(
                        {
                            "call_id": kwargs.get("call_id"),
                            "success": result.success,
                            "segments": result.metadata.get("send_results", []),
                            "completed_ns": time_ns(),
                        },
                        handle,
                        ensure_ascii=False,
                    )
                os.link(provisional, path)
            except FileExistsError:
                pass
            except OSError:
                log.warning("d11_native_reply_receipt_unavailable")
            finally:
                if provisional:
                    provisional.unlink(missing_ok=True)
            return result

        module.execute_reply = observed


class CompletionFinder(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname != MODULE:
            return None
        spec = PathFinder.find_spec(fullname, path, target)
        if spec and spec.loader:
            spec.loader = CompletionLoader(spec.loader)
        return spec


if receipt:
    sys.meta_path.insert(0, CompletionFinder())
