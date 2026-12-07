"""集中存放课件生成相关的提示词模块。"""

from .diagram_content import (
    DIAGRAM_CONTENT_PROMPT,
    build_diagram_user_prompt,
    inject_diagram_enhance,
)

__all__ = ["DIAGRAM_CONTENT_PROMPT", "build_diagram_user_prompt", "inject_diagram_enhance"]
