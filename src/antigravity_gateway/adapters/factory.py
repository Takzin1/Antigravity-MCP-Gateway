from __future__ import annotations

from ..config import GatewayConfig
from .base import Adapter


def make_adapter(cfg: GatewayConfig) -> Adapter:
    rt = cfg.runtime
    if rt.adapter == "fake":
        from .fake import FakeAdapter

        return FakeAdapter(rt.fake_delay_s)
    if rt.adapter == "cli":
        from .cli import CliAdapter

        return CliAdapter(rt.agy_path, sandbox=rt.sandbox, edit_mode=rt.edit_mode, skip_permissions=rt.allow_dangerously_skip_permissions,
                          max_output_chars=cfg.limits.max_output_chars)
    if rt.adapter == "acp":
        from .acp import AcpAdapter

        return AcpAdapter(rt.agy_path, sandbox=rt.sandbox, max_output_chars=cfg.limits.max_output_chars)
    if rt.adapter == "sdk":
        from .sdk import SdkAdapter

        return SdkAdapter(rt.model, cfg.limits.max_output_chars)
    raise ValueError(f"unknown adapter {rt.adapter}")
