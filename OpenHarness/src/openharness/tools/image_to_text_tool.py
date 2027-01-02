"""Convert images to text descriptions using a multimodal model.

This tool acts as a bridge for pure-text models: when the user attaches an
image but the active model cannot process images natively, the agent loop
(or the model itself) can invoke this tool to obtain a text/JSON description
of the image via a separately configured vision-capable model.
"""

from __future__ import annotations

import base64
import logging
import re
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel, Field

from openharness.api.openai_client import OpenAICompatibleClient
from openharness.tools.base import BaseTool, ToolExecutionContext, ToolResult

log = logging.getLogger(__name__)

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


def _sanitize_vision_output(text: str) -> str:
    """Strip any leaked <think>/...</think> markers from vision model output.

    Some reasoning-capable vision models emit an unpaired closing ``</think>``
    even when thinking is disabled. Leaving that special token inside a user
    message confuses downstream reasoning models into ignoring the description.
    """
    cleaned = _THINK_BLOCK_RE.sub("", text or "")
    if "</think>" in cleaned:
        after = cleaned.rsplit("</think>", 1)[-1].strip()
        cleaned = after if after else cleaned.replace("</think>", "")
    cleaned = cleaned.replace("<think>", "").replace("</think>", "")
    return cleaned.strip()


# Default system prompt for image description.
_DEFAULT_VISION_PROMPT = (
    "You are an image description assistant. "
    "Describe the image in detail, including any text, objects, people, "
    "colors, layout, and context. If the image contains code, UI screenshots, "
    "diagrams, or data visualizations, describe them precisely so that a "
    "text-only AI model can understand the content."
)


class ImageToTextToolInput(BaseModel):
    """Arguments for converting an image to text."""

    image_data: str | None = Field(
        default=None,
        description="Base64-encoded image data. Provide either image_data or image_path.",
    )
    image_path: str | None = Field(
        default=None,
        description="Local file path to the image. Provide either image_data or image_path.",
    )
    prompt: str = Field(
        default=_DEFAULT_VISION_PROMPT,
        description="Custom instruction for describing the image. "
        "Defaults to a general-purpose description prompt.",
    )
    media_type: str = Field(
        default="image/png",
        description="MIME type of the image (e.g. image/png, image/jpeg, image/webp). "
        "Only used when image_data is provided.",
    )
    max_tokens: int = Field(
        default=2048,
        ge=256,
        le=16384,
        description="Maximum tokens for the vision model response.",
    )


class ImageToTextTool(BaseTool):
    """Use a multimodal model to describe an image and return text."""

    name = "image_to_text"
    description = (
        "Convert an image to a detailed text description using a vision-capable model. "
        "Use this when you need to understand the content of an image but your current "
        "model does not support image input."
    )
    input_model = ImageToTextToolInput

    async def execute(
        self, arguments: ImageToTextToolInput, context: ToolExecutionContext
    ) -> ToolResult:
        # 1. Resolve image data
        image_data, media_type = await self._resolve_image(arguments, context)
        if image_data is None:
            return ToolResult(
                output="image_to_text failed: provide either image_data (base64) or image_path",
                is_error=True,
            )

        # 2. Get vision model config from context metadata
        vision_config = context.metadata.get("vision_model_config", {})
        if not isinstance(vision_config, dict):
            vision_config = {}

        model = vision_config.get("model", "")
        base_url = vision_config.get("base_url", "")

        if not model:
            log.warning(
                "image_to_text: vision model not configured. "
                "Set vision.model in settings."
            )
            return ToolResult(
                output=(
                    "image_to_text failed: vision model is not configured. "
                    "Please set vision.model in your settings, "
                    "or configure the OPENHARNESS_VISION_MODEL environment variable."
                ),
                is_error=True,
            )

        # Resolve the active profile credential on every call, matching the
        # main model client, so an expired key is replaced without a restart.
        api_key_resolver = context.metadata.get("vision_api_key_resolver")
        if not callable(api_key_resolver):
            return ToolResult(
                output="image_to_text failed: no API key resolver for the vision model.",
                is_error=True,
            )
        try:
            api_key = cast(str, api_key_resolver())
        except Exception as exc:
            log.exception("image_to_text: failed to resolve API key for vision model")
            return ToolResult(
                output=f"image_to_text failed: cannot resolve API key: {exc}",
                is_error=True,
            )
        if not api_key:
            return ToolResult(
                output="image_to_text failed: no API key available for the vision model.",
                is_error=True,
            )

        # 3. Call the vision model
        try:
            description = await self._call_vision_model(
                image_data=image_data,
                media_type=media_type or arguments.media_type,
                prompt=arguments.prompt,
                model=model,
                api_key=api_key,
                base_url=base_url,
                max_tokens=arguments.max_tokens,
            )
        except Exception as exc:
            log.exception("image_to_text: vision model call failed")
            return ToolResult(
                output=f"image_to_text failed: vision model error: {exc}",
                is_error=True,
            )

        return ToolResult(
            output=(
                f"[Image description via {model}]\n\n{description}"
            )
        )

    def is_read_only(self, arguments: BaseModel) -> bool:
        del arguments
        return True

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    async def _resolve_image(
        arguments: ImageToTextToolInput,
        context: ToolExecutionContext,
    ) -> tuple[str | None, str | None]:
        """Resolve image data from either base64 string or file path."""
        if arguments.image_data:
            return arguments.image_data, arguments.media_type

        if arguments.image_path:
            path = Path(arguments.image_path)
            if not path.is_absolute():
                path = context.cwd / path
            path = path.expanduser().resolve()

            if not path.exists():
                log.warning("image_to_text: image not found at %s", path)
                return None, None

            try:
                raw = path.read_bytes()
                data = base64.b64encode(raw).decode("ascii")
            except OSError as exc:
                log.warning("image_to_text: failed to read %s: %s", path, exc)
                return None, None

            # Guess media type from extension
            ext = path.suffix.lower()
            media_type = {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".gif": "image/gif",
                ".webp": "image/webp",
                ".bmp": "image/bmp",
                ".svg": "image/svg+xml",
            }.get(ext, "image/png")

            return data, media_type

        return None, None

    @staticmethod
    async def _call_vision_model(
        *,
        image_data: str,
        media_type: str,
        prompt: str,
        model: str,
        api_key: str,
        base_url: str,
        max_tokens: int,
    ) -> str:
        """Call the vision model via OpenAI-compatible API."""
        # 视觉模型仅需直接输出图片描述，关闭思考模式避免吐出未配对 </think> 污染主模型上下文
        client = OpenAICompatibleClient(
            api_key=api_key,
            base_url=base_url or None,
            enable_thinking=False,
        )

        from openharness.api.client import ApiMessageRequest
        from openharness.engine.messages import (
            ConversationMessage,
            ImageBlock,
            TextBlock,
        )

        # Build a user message with the image
        user_content: list[Any] = [TextBlock(text=prompt)]
        user_content.append(
            ImageBlock(
                media_type=media_type,
                data=image_data,
            )
        )
        user_message = ConversationMessage(role="user", content=user_content)

        # Stream the response and collect text
        collected_text = ""
        async for event in client.stream_message(
            ApiMessageRequest(
                model=model,
                messages=[user_message],
                system_prompt="",
                max_tokens=max_tokens,
                tools=[],
            )
        ):
            from openharness.api.client import ApiTextDeltaEvent, ApiMessageCompleteEvent

            if isinstance(event, ApiTextDeltaEvent):
                collected_text += event.text
            elif isinstance(event, ApiMessageCompleteEvent):
                # Also grab any text from the final message
                text = event.message.text
                if text and text not in collected_text:
                    collected_text = text

        return _sanitize_vision_output(collected_text) or "(no description returned)"
