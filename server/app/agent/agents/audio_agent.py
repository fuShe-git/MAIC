"""音频合成子 agent（迁自旧 audio_node）。

台词复用大纲里的口播讲稿（流程页用 narration，普通页用 context），不调模型二次生成；
每页按知识点 / 结构图步骤拆成多段分别合成 TTS，结果写入 audioList[].segments，
同时保留页级 context/audio_path/duration 兼容字段。
各模块并发合成、模块内各段也并发合成，单页 TTS 失败上报失败清单
（stage=audio）并走时长估算兜底，不阻断整体。支持只重跑指定 ind
（pageTargets，与页面重试同一口径）。
"""

import asyncio
import logging
from pathlib import Path
from typing import Optional
from uuid import uuid4

from app.agent.nodes import _clean_script, _emit
from app.core.paths import user_audio_dir
from app.tools.audioCreate import tts_save
from app.tools.videoExport import estimate_duration, read_duration

logger = logging.getLogger(__name__)

# edge-tts 对突发并发敏感，限制同时发起的 TTS 请求数
MAX_CONCURRENT_TTS = 5


def split_module_segments(module: dict) -> list[str]:
    """把一个模块的口播讲稿按知识点/结构图步骤拆成清洗后的段列表。

    普通页的 `context[]` 是与 `title[]` 一一对应的知识点口播稿；流程图页另写有
    与节点一一对应的 `narration[]`（`context[]` 留作流程图页面文案），天然就是
    分段单元，无需再调模型改写。
    """
    raw = module.get("narration") or module.get("context") or []
    if isinstance(raw, str):
        raw = [line for line in raw.splitlines() if line.strip()]
    segments = []
    for item in raw:
        text = _clean_script(item)
        if text:
            segments.append(text)
    return segments


async def synthesize_module_segments(
    module: dict,
    audio_dir: str | Path,
    tts_sem: Optional[asyncio.Semaphore] = None,
) -> tuple[dict, list[dict]]:
    """按段合成某页的 TTS，返回 (audioList 项, 失败清单)。

    单段失败只记日志并进失败清单，该段无音频但不影响其余段与整堂课；
    页级 `context`/`audio_path`/`duration` 作为兼容字段仍一并给出。
    """
    ind = int(module.get("ind") or 0)
    texts = split_module_segments(module)
    script = "\n".join(texts)
    failures: list[dict] = []

    async def _one(seg_index: int, text: str) -> dict:
        audio_path = ""
        duration = estimate_duration(text)
        if not text:
            return {"context": text, "audio_path": "", "duration": duration}
        target = Path(audio_dir) / f"{uuid4().hex}.mp3"
        try:
            if tts_sem is None:
                await tts_save(text, target)
            else:
                async with tts_sem:
                    await tts_save(text, target)
            audio_path = str(target)
            try:
                duration = read_duration(target)
            except Exception as exc:
                logger.warning("第 %s 页第 %s 段音频时长读取失败，按字数估算：%s", ind, seg_index + 1, exc)
        except Exception as exc:
            logger.warning("第 %s 页第 %s 段 TTS 合成失败，该段将无旁白：%s", ind, seg_index + 1, exc)
            failures.append({"ind": ind, "stage": "audio", "error": str(exc)[:200]})
        return {"context": text, "audio_path": audio_path, "duration": duration}

    segments = list(await asyncio.gather(*(_one(i, text) for i, text in enumerate(texts))))
    total_duration = sum(float(seg.get("duration") or 0) for seg in segments)
    first_path = next((seg["audio_path"] for seg in segments if seg.get("audio_path")), "")
    item = {
        "ind": ind,
        "context": script,
        "audio_path": first_path,
        "duration": total_duration,
        "segments": segments,
    }
    return item, failures


async def audio_agent(state: dict) -> dict:
    """把每个模块的口播讲稿按段合成 TTS 音频，并读回时长。"""
    catalog: list = state.get("catalogList") or []
    if not catalog:
        return {"audioList": [], "stageDone": {"audio": True}}

    existing = {
        int(item.get("ind") or 0): item
        for item in (state.get("audioList") or [])
        if isinstance(item, dict)
    }
    targets = {int(ind) for ind in (state.get("pageTargets") or [])}

    todo = [
        module
        for module in catalog
        if int(module.get("ind") or 0) not in existing
        or (targets and int(module.get("ind") or 0) in targets)
    ]
    if not todo:
        return {"stageDone": {"audio": True}}

    total = len(todo)
    _emit("audio", "start", total=total, message="正在合成音频…")
    audio_dir = user_audio_dir(str(state.get("phone") or ""))
    audio_dir.mkdir(parents=True, exist_ok=True)

    failures: list[dict] = []
    audio_done = 0
    tts_sem = asyncio.Semaphore(MAX_CONCURRENT_TTS)

    async def _synthesize(module: dict) -> tuple[int, dict]:
        nonlocal audio_done
        item, seg_failures = await synthesize_module_segments(module, audio_dir, tts_sem)
        for row in seg_failures:
            failures.append(row)
            _emit("audio", "failed", ind=row["ind"], message=f"第 {row['ind']} 页 · 音频合成失败")
        audio_done += 1
        _emit("audio", "progress", current=audio_done, total=total)
        return int(module.get("ind") or 0), item

    results = await asyncio.gather(*(_synthesize(module) for module in todo))
    new_items = dict(results)

    audio_list = [
        new_items.get(int(module.get("ind") or 0))
        or existing.get(int(module.get("ind") or 0))
        or {
            "ind": int(module.get("ind") or 0),
            "context": _clean_script("\n".join(module.get("context") or [])),
            "audio_path": "",
            "duration": estimate_duration(""),
            "segments": [
                {"context": text, "audio_path": "", "duration": estimate_duration(text)}
                for text in split_module_segments(module)
            ],
        }
        for module in catalog
    ]

    return {
        "audioList": audio_list,
        "failedPages": failures,
        "stageDone": {"audio": True},
    }
