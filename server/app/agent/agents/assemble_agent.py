"""课件组装子 agent（迁自旧 html_audio_assemble）+ quizList 追加 + MySQL 快照落库。

常规课件组装完成后会把第一页 HTML 截图上传 OSS，并把公网地址写入资产库，
历史列表直接渲染该地址，不再按需调用封面截图接口。

- 常规：页面 + 音频组装成自包含课件 HTML，课后练习作为最后一页课件之后的独立一页，
  讲解播完自动进入，答题表单直接展示，落盘并写资产库；
- quiz_only 意图（新增能力 3）：把测验页追加到历史课件 HTML 并更新同一条 DB 记录；
  无历史课件则生成独立测验页（无音频）新建记录，此时练习直接展示；
- 落库走 asyncio.to_thread（MySQL 访问是同步 IO），异常只记日志不阻断生成；
- MP4 导出注释块原样保留（暂不导出视频）。
"""

import asyncio
import json
import logging
import re
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Optional
from uuid import uuid4

from app.agent.nodes import _emit, localized
from app.agent.sessions import get_snapshot, save_snapshot, update_snapshot
from app.core.config import get_settings
from app.core.paths import user_videos_dir
from app.storage import course_db
from app.tools.audioOss import attach_audio_urls, oss_enabled, upload_cover_bytes
from app.tools.courseAssemble import (
    build_course_html,
    build_quiz_page_frame,
    cleanup_audio_outputs,
)

logger = logging.getLogger(__name__)

# 封面与大纲缩略图保持同一 16:9 视口；失败时重试 2 次后静默降级
_COVER_VIEWPORT = (1280, 720)
_COVER_TIMEOUT = get_settings().html_check_cover_timeout
_COVER_ATTEMPTS = 3
_COVER_RETRY_DELAY = 0.5
_SCRIPT_RE = re.compile(r"<script\b[\s\S]*?</script>", re.IGNORECASE)

# 旧版弹出式练习片段标记：仅用于清理历史课件，避免和新练习页重复
_QUIZ_START = "<!-- QUIZ_SECTION_START -->"
_QUIZ_END = "<!-- QUIZ_SECTION_END -->"
_QUIZ_PAGE_START = "<!-- QUIZ_PAGE_START -->"
_QUIZ_PAGE_END = "<!-- QUIZ_PAGE_END -->"

_QUIZ_STYLE = """
<style>
  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; }
  body { background: #FFF9EA; font-family: 'PingFang SC', 'Microsoft YaHei', system-ui, sans-serif; }
  .quiz-block { width: 100%; height: 100%; overflow-y: auto; padding: 28px 36px; }
  .quiz-heading { color: #E4620B; font-size: 24px; margin: 0 0 20px; }
  .quiz-item { margin-bottom: 22px; color: #4A4A4A; font-size: 16px; line-height: 1.7; }
  .quiz-q { font-size: 17px; font-weight: 600; color: #333; }
  .quiz-tag { display: inline-block; margin-left: 8px; padding: 1px 8px; border-radius: 6px; background: #FFE2C4; color: #B45309; font-size: 12px; font-weight: 500; }
  .quiz-options { display: flex; flex-direction: column; gap: 8px; margin-top: 10px; }
  .quiz-opt { display: flex; align-items: center; gap: 10px; padding: 9px 14px; border: 1px solid #EBD9BC; border-radius: 8px; background: #fff; cursor: pointer; }
  .quiz-opt:hover { border-color: #EC6520; }
  .quiz-opt input { width: 16px; height: 16px; accent-color: #EC6520; cursor: pointer; }
  .quiz-feedback { display: none; margin-top: 10px; padding: 8px 12px; border-radius: 6px; background: #FFF3E0; font-size: 14px; }
  .quiz-ok { color: #2E8B57; } .quiz-no { color: #C0392B; }
  .quiz-submit-wrap { text-align: center; margin-top: 28px; }
  #quizSubmit { background: #EC6520; color: #fff; border: 0; border-radius: 999px; padding: 13px 46px; font-size: 17px; cursor: pointer; box-shadow: 0 6px 18px rgba(236,101,32,.3); }
  .quiz-result { display: none; margin-top: 22px; text-align: center; font-size: 20px; color: #E4620B; }
  .quiz-result strong { font-size: 26px; }
  .quiz-cover { position: relative; width: 100%; height: 100%; overflow: hidden; display: flex;
    align-items: center; justify-content: center; color: #fff;
    background: radial-gradient(circle at 75% 22%, #252d52 0, #171d34 46%, #111627 100%); }
  .quiz-cover-page { position: absolute; top: 12px; right: 26px; font-size: 62px; font-weight: 800;
    line-height: 1; color: rgba(255, 255, 255, .06); letter-spacing: 2px; }
  .quiz-cover-ring { position: absolute; border-radius: 50%; pointer-events: none; }
  .quiz-cover-ring.is-top { width: 320px; height: 320px; top: -92px; right: -44px;
    border: 26px solid rgba(129, 105, 255, .10); border-left-color: transparent; border-bottom-color: transparent; }
  .quiz-cover-ring.is-bottom { width: 260px; height: 260px; bottom: -130px; left: -76px;
    border: 34px solid rgba(129, 105, 255, .07); }
  .quiz-cover-content { position: relative; z-index: 1; text-align: center; }
  .quiz-cover-icon { width: 84px; height: 84px; margin: 0 auto 22px; border-radius: 22px;
    background: linear-gradient(145deg, #7c5cff, #5b3fd6); display: flex; align-items: center;
    justify-content: center; box-shadow: 0 16px 40px rgba(108, 78, 255, .35); }
  .quiz-cover-icon svg { width: 40px; height: 40px; }
  .quiz-cover-title { font-size: 30px; font-weight: 700; margin: 0 0 10px; letter-spacing: 1px; }
  .quiz-cover-subtitle { font-size: 15px; color: #a9aec9; margin: 0 0 26px; }
  .quiz-cover-meta { display: flex; gap: 14px; justify-content: center; margin-bottom: 34px; }
  .quiz-chip { display: inline-flex; align-items: center; gap: 7px; padding: 7px 14px;
    border-radius: 999px; background: rgba(124, 92, 255, .18); border: 1px solid rgba(124, 92, 255, .35);
    font-size: 14px; color: #e6e2ff; }
  .quiz-chip svg { width: 16px; height: 16px; }
  .quiz-start { border: 0; border-radius: 999px; padding: 15px 42px; font-size: 17px;
    font-weight: 600; color: #fff; cursor: pointer; background: linear-gradient(90deg, #8b5cf6, #6d4aff);
    box-shadow: 0 12px 30px rgba(109, 74, 255, .45); }
  .quiz-start:hover { filter: brightness(1.08); }
</style>
"""

_QUIZ_SCRIPT = r"""
<script>
(function () {
  var answers = __ANSWERS__;
  var analyses = __ANALYSES__;
  var ui = __QUIZ_UI__;
  var total = answers.length;
  var form = document.getElementById('quizForm');
  var block = document.getElementById('quizBlock');
  var cover = document.getElementById('quizCover');
  var startBtn = document.getElementById('quizStart');
  var submitBtn = document.getElementById('quizSubmit');
  var result = document.getElementById('quizResult');

  // 封面 → 题目：点「开始答题」才展示题目
  function startQuiz() {
    if (cover) cover.style.display = 'none';
    if (block) { block.style.display = 'block'; window.scrollTo(0, 0); }
  }
  if (startBtn) startBtn.addEventListener('click', startQuiz);

  // 重新观看：回到封面并清空答题状态；播放脚本收到同一事件后回到第一页
  function resetQuiz() {
    if (cover) cover.style.display = 'flex';
    if (block) block.style.display = 'none';
    if (form) form.reset();
    if (submitBtn) submitBtn.style.display = 'none';
    if (result) { result.style.display = 'none'; result.innerHTML = ''; }
    for (var i = 0; i < total; i++) {
      var fb = document.getElementById('fb' + i);
      if (fb) { fb.style.display = 'none'; fb.innerHTML = ''; }
      if (form) {
        var items = form.querySelectorAll('input[name="q' + i + '"]');
        for (var k = 0; k < items.length; k++) items[k].disabled = false;
      }
    }
  }
  // 事件由父课件文档派发，iframe 内需跨文档监听；拿不到父文档时退化为监听自身
  try { window.parent.document.addEventListener('course:rewatch', resetQuiz); } catch (e) {}
  document.addEventListener('course:rewatch', resetQuiz);

  // 兼容老课件播放器：新播放器自己会标记 quiz-mode，只有老课件才需要这里轮询同步
  try {
    if (window.parent.__courseQuizPage) throw new Error('quiz-mode handled by player');
    var parentDoc = window.parent.document;
    var selfFrame = parentDoc.querySelector('.page[data-quiz-page="1"]');
    if (selfFrame && parentDoc.body && parentDoc.defaultView) {
      var syncQuizMode = function () {
        parentDoc.body.classList.toggle('quiz-mode', selfFrame.classList.contains('active'));
      };
      syncQuizMode();
      parentDoc.defaultView.setInterval(syncQuizMode, 300);
    }
  } catch (e) {}

  function checkComplete() {
    if (!submitBtn || !form) return;
    var all = total > 0;
    for (var i = 0; i < total; i++) {
      if (!form.querySelectorAll('input[name="q' + i + '"]:checked').length) { all = false; break; }
    }
    submitBtn.style.display = all ? 'inline-block' : 'none';
  }
  if (form) form.addEventListener('change', checkComplete);

  if (form) form.addEventListener('submit', function (e) {
    e.preventDefault();
    if (!total) return;
    var score = 0;
    var perScore = 100 / total;
    for (var i = 0; i < total; i++) {
      var picked = [];
      var checked = form.querySelectorAll('input[name="q' + i + '"]:checked');
      for (var j = 0; j < checked.length; j++) picked.push(parseInt(checked[j].value, 10));
      picked.sort(function (a, b) { return a - b; });
      var correct = (answers[i] || []).slice().sort(function (a, b) { return a - b; });
      var ok = picked.length === correct.length &&
        picked.every(function (v, k) { return v === correct[k]; });
      if (ok) score += perScore;
      var fb = document.getElementById('fb' + i);
      if (fb) {
        var letters = correct.map(function (v) { return String.fromCharCode(65 + v); }).join(ui.letterJoiner);
        fb.innerHTML = ok
          ? '<span class="quiz-ok">' + ui.correct + '</span>'
          : '<span class="quiz-no">' + ui.wrong + '</span>' + ui.correctAnswer + letters +
            (analyses[i] ? ui.analysis + analyses[i] : '');
        fb.style.display = 'block';
      }
      var inputs = form.querySelectorAll('input[name="q' + i + '"]');
      for (var k = 0; k < inputs.length; k++) inputs[k].disabled = true;
    }
    if (submitBtn) submitBtn.style.display = 'none';
    if (result) {
      result.style.display = 'block';
      result.innerHTML = ui.score + '<strong>' + Math.round(score) + '</strong>' + ui.scoreUnit;
    }
  });
})();
</script>
"""


def build_quiz_page_html(quiz_list: list[dict], page_no: int = 0) -> str:
    """生成自包含的课后练习页文档：封面 + 题目，作为课件最后一页。

    页面初始只展示封面，点「开始答题」后才显示题目；
    答案以 JSON 内嵌供页内脚本计分，页面初始不展示答案。
    """
    if not quiz_list:
        return ""

    entries: list[tuple[dict, list[int], str]] = []
    for quiz in quiz_list:
        raw = quiz.get("answer")
        if isinstance(raw, (list, tuple)):
            nums = []
            for value in raw:
                try:
                    nums.append(int(value))
                except (TypeError, ValueError):
                    continue
        else:
            try:
                nums = [int(raw)]
            except (TypeError, ValueError):
                nums = []
        if not nums or not str(quiz.get("question") or "").strip():
            continue
        entries.append((quiz, nums, escape(str(quiz.get("analysis") or ""))[:300]))

    if not entries:
        return ""

    items: list[str] = []
    answers: list[list[int]] = []
    analyses: list[str] = []
    for i, (quiz, ans, analysis) in enumerate(entries):
        answers.append(ans)
        analyses.append(analysis)
        multiple = len(ans) > 1
        qtype = "checkbox" if multiple else "radio"
        tag = (
            '<span class="quiz-tag">' + localized("多选", "Multiple answers") + '</span>'
            if multiple else ""
        )
        options = "".join(
            '<label class="quiz-opt"><input type="' + qtype + '" name="q' + str(i) +
            '" value="' + str(idx) + '"><span>' + chr(65 + idx) + '. ' +
            escape(str(opt)) + '</span></label>'
            for idx, opt in enumerate(quiz.get("options") or [])
        )
        items.append(
            '<div class="quiz-item"><div class="quiz-q">' + str(i + 1) + '. ' +
            escape(str(quiz.get("question") or "")) + tag +
            '</div><div class="quiz-options">' + options +
            '</div><div class="quiz-feedback" id="fb' + str(i) + '"></div></div>'
        )

    answers_json = json.dumps(answers, ensure_ascii=False).replace("</", "<\\/")
    analyses_json = json.dumps(analyses, ensure_ascii=False).replace("</", "<\\/")
    quiz_ui = {
        "correct": localized("✓ 回答正确", "✓ Correct"),
        "wrong": localized("✗ 回答错误", "✗ Incorrect"),
        "correctAnswer": localized("　正确答案：", " Correct answer: "),
        "analysis": localized("　解析：", " Explanation: "),
        "score": localized("得分：", "Score: "),
        "scoreUnit": localized(" 分", " pts"),
        "letterJoiner": localized("、", ", "),
    }
    ui_json = json.dumps(quiz_ui, ensure_ascii=False).replace("</", "<\\/")
    script = (
        _QUIZ_SCRIPT.replace("__ANSWERS__", answers_json)
        .replace("__ANALYSES__", analyses_json)
        .replace("__QUIZ_UI__", ui_json)
    )
    title = localized("课后练习", "Practice quiz")
    pie_icon = (
        '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">'
        '<circle cx="12" cy="12" r="8.5" stroke="#fff" stroke-width="1.8"/>'
        '<path d="M12 3.5V12h8.5" stroke="#fff" stroke-width="1.8" stroke-linecap="round"/>'
        '<path d="M12 12l6 6" stroke="#fff" stroke-width="1.8" stroke-linecap="round"/></svg>'
    )
    list_icon = (
        '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">'
        '<path d="M8 6h12M8 12h12M8 18h12" stroke="#c4b5fd" stroke-width="2" stroke-linecap="round"/>'
        '<circle cx="4" cy="6" r="1" fill="#c4b5fd"/><circle cx="4" cy="12" r="1" fill="#c4b5fd"/>'
        '<circle cx="4" cy="18" r="1" fill="#c4b5fd"/></svg>'
    )
    score_icon = (
        '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">'
        '<path d="M4 17a8 8 0 1 1 16 0" stroke="#c4b5fd" stroke-width="2" stroke-linecap="round"/>'
        '<path d="M12 17l4-5" stroke="#c4b5fd" stroke-width="2" stroke-linecap="round"/></svg>'
    )
    cover = (
        '<section class="quiz-cover" id="quizCover">'
        '<div class="quiz-cover-ring is-top"></div><div class="quiz-cover-ring is-bottom"></div>'
        + ('<span class="quiz-cover-page">{:02d}</span>'.format(page_no) if page_no else '')
        + '<div class="quiz-cover-content">'
        '<div class="quiz-cover-icon">' + pie_icon + '</div>'
        '<h1 class="quiz-cover-title">' + localized("随堂测验", "Practice quiz") + '</h1>'
        '<p class="quiz-cover-subtitle">' +
        localized("检测你的学习成果", "Check what you have learned") + '</p>'
        '<div class="quiz-cover-meta">'
        '<span class="quiz-chip">' + list_icon + str(len(entries)) +
        localized(" 道题", " questions") + '</span>'
        '<span class="quiz-chip">' + score_icon +
        localized("共 100 分", "100 pts total") + '</span>'
        '</div>'
        '<button type="button" class="quiz-start" id="quizStart">' +
        localized("开始答题", "Start quiz") + ' ›</button>'
        '</div></section>'
    )
    return (
        '<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="UTF-8">'
        '<title>' + title + '</title>' + _QUIZ_STYLE + '</head><body>' + cover +
        '<section class="quiz-block" id="quizBlock" style="display:none">'
        '<h2 class="quiz-heading">' + title + '</h2>'
        '<form id="quizForm" novalidate>' + "".join(items) +
        '<div class="quiz-submit-wrap"><button type="submit" id="quizSubmit" style="display:none;">' +
        localized("提交", "Submit") + '</button></div>'
        '<div class="quiz-result" id="quizResult"></div></form></section>' +
        script + '</body></html>'
    )


def _strip_legacy_quiz_section(course_html: str) -> str:
    """移除旧版弹出式练习片段，避免与新的练习页重复。"""
    start = course_html.find(_QUIZ_START)
    end = course_html.find(_QUIZ_END)
    if start != -1 and end > start:
        return course_html[:start] + course_html[end + len(_QUIZ_END):]
    return course_html


def attach_quiz_page(course_html: str, quiz_page_html: str) -> str:
    """把练习页插入课件舞台末尾；重复追加时替换旧练习页。"""
    if not quiz_page_html or not quiz_page_html.strip():
        return course_html
    course_html = _strip_legacy_quiz_section(course_html)
    frame = build_quiz_page_frame(quiz_page_html)
    start = course_html.find(_QUIZ_PAGE_START)
    end = course_html.find(_QUIZ_PAGE_END)
    if start != -1 and end > start:
        return course_html[:start + len(_QUIZ_PAGE_START)] + "\n" + frame + "\n" + course_html[end:]
    # 老课件没有练习页插槽：插进舞台内部，排在所有内容页之后
    marker = '<div class="stage">'
    open_at = course_html.find(marker)
    if open_at == -1:
        return course_html
    close_at = course_html.find('</div>', open_at + len(marker))
    if close_at == -1:
        return course_html
    return course_html[:close_at] + frame + "\n" + course_html[close_at:]


def _build_quiz_only_page(topic: str, quiz_list: list[dict], theme: Optional[dict] = None) -> str:
    """无历史课件时的独立测验页：只有一份练习页，复用同一套播放器外壳。"""
    quiz_title = localized("课后测验", "Practice quiz")
    return build_course_html(
        topic or quiz_title,
        [],
        [],
        quiz_html=build_quiz_page_html(quiz_list, page_no=1),
    )


async def assemble_agent(state: dict) -> dict:
    """整理页面 + 音频 + 练习，组装课件 HTML 并写 MySQL 快照。"""
    from app.tools.videoExport import estimate_duration  # noqa: F401  MP4 恢复时需要

    topic = (state.get("topic") or state.get("userIssue") or "课件").strip()
    pages = list(state.get("pageList") or [])
    # 主题校验跳过的页不进 pageList，同步过滤其旁白，避免最终课件/资产库出现多余音频
    page_inds = {int(page.get("ind") or 0) for page in pages if isinstance(page, dict)}
    audios = [
        item for item in (state.get("audioList") or [])
        if isinstance(item, dict) and int(item.get("ind") or 0) in page_inds
    ]
    quiz_list = list(state.get("quizList") or [])
    intent = str(state.get("intent") or "new_lecture")
    session_id = state.get("sessionId") or ""
    phone = str(state.get("phone") or "").strip()
    theme = state.get("selectedTheme") or {}

    _emit("assemble", "start", total=len(pages), message="正在组装课件…")

    # quiz_only：优先追加到历史课件，其次生成独立测验页
    if intent == "quiz_only":
        result = await _assemble_quiz_only(phone, topic, quiz_list, session_id, theme)
        _emit("assemble", "done", message="课件组装完成")
        return result

    if not pages:
        logger.warning("没有页面，跳过组装与导出")
        _emit("assemble", "done", message="没有可组装的页面")
        return {"courseHtml": "", "videoUrl": "", "stageDone": {"assemble": True}}

    video_dir = user_videos_dir(phone)
    video_dir.mkdir(parents=True, exist_ok=True)
    uid = uuid4().hex

    # 0. 旁白音频上传 OSS，HTML 里只写直链（OSS 未配置时内部跳过，组装层回退 base64）
    audios = await asyncio.to_thread(attach_audio_urls, uid, audios)

    # 1. 组装课件 HTML（每页 OSS 音频直链 + 固定播放 JS），课后练习作为最后一页
    course_html = build_course_html(
        topic,
        pages,
        audios,
        quiz_html=build_quiz_page_html(quiz_list, page_no=len(pages) + 1),
    )
    course_path = video_dir / f"{uid}.html"
    course_path.write_text(course_html, encoding="utf-8")
    cleanup_audio_outputs(phone)
    # 封面失败不阻断课件交付：build_course_cover 内部已重试并降级为空串
    cover_url, cover_key = await build_course_cover(pages, uid)
    _emit("assemble", "done", message="课件组装完成")

    # 2. 写资产库快照（to_thread 包裹同步 MySQL 调用）；失败页非空标记 partial
    failed = list(state.get("failedPages") or [])
    status = "partial" if failed else "done"
    await _save_course_record(
        phone,
        course_id=uid,
        topic=topic,
        status=status,
        page_count=len(pages),
        html_path=str(course_path),
        catalog_list=state.get("catalogList") or [],
        page_list=pages,
        audio_list=audios,
        quiz_list=quiz_list,
        cover_url=cover_url,
        cover_key=cover_key,
    )
    save_snapshot(
        phone,
        session_id,
        {
            "topic": topic,
            "catalogList": state.get("catalogList") or [],
            "pageList": pages,
            "audioList": audios,
            "quizList": quiz_list,
            "selectedTheme": theme,
            "courseId": uid,
            "courseHtml": str(course_path),
            "failedPages": failed,
            "coverUrl": cover_url,
            "coverKey": cover_key,
        },
    )

    # 3. 截帧 + FFmpeg 合成 MP4；与课件 HTML 不冲突（MP4 只依赖前面产物）。
    #    暂不导出视频（等待页只需课件 HTML 即可开始学习），需要时取消下方注释即可恢复。
    # audio_by_ind = {int(a.get("ind") or 0): a for a in audios}
    # audio_paths: list[str] = []
    # durations: list[float] = []
    # for page in pages:
    #     audio = audio_by_ind.get(int(page.get("ind") or 0), {})
    #     audio_paths.append(str(audio.get("audio_path") or ""))
    #     duration = audio.get("duration")
    #     if not duration:
    #         duration = estimate_duration(str(page.get("context") or ""))
    #     durations.append(float(duration))
    #
    # video_path = ""
    # try:
    #     frames = await render_page_frames([page["htmlpage"] for page in pages])
    #     video_path = str(
    #         await asyncio.to_thread(export_mp4, frames, audio_paths, durations, video_dir)
    #     )
    # except Exception as exc:
    #     logger.warning("视频导出失败，本次仅交付课件 HTML：%s", exc)

    video_path = ""  # 暂不导出视频，恒为空串

    return {
        "courseHtml": str(course_path),
        "videoUrl": video_path,
        "stageDone": {"assemble": True},
    }


async def _assemble_quiz_only(
    phone: str,
    topic: str,
    quiz_list: list[dict],
    session_id: str,
    theme: Optional[dict] = None,
) -> dict:
    """quiz_only 产物（R6）：追加练习页到历史课件或生成独立测验页。"""
    snapshot = get_snapshot(phone, session_id)
    quiz_page_html = build_quiz_page_html(
        quiz_list, page_no=len(snapshot.get("pageList") or []) + 1 if snapshot else 1
    )
    video_dir = user_videos_dir(phone)
    video_dir.mkdir(parents=True, exist_ok=True)

    # 1. 有历史课件：练习页追加到原 HTML 文件的最后一页之后，更新同一条 DB 记录
    if snapshot and snapshot.get("courseId") and snapshot.get("courseHtml"):
        course_path = Path(str(snapshot["courseHtml"]))
        try:
            original = course_path.read_text(encoding="utf-8")
            course_path.write_text(attach_quiz_page(original, quiz_page_html), encoding="utf-8")
            merged_quiz = list(snapshot.get("quizList") or []) + list(quiz_list)
            await _save_course_record(
                phone,
                course_id=str(snapshot["courseId"]),
                topic=str(snapshot.get("topic") or topic),
                status="done",
                page_count=len(snapshot.get("pageList") or []),
                html_path=str(course_path),
                catalog_list=snapshot.get("catalogList") or [],
                page_list=snapshot.get("pageList") or [],
                audio_list=snapshot.get("audioList") or [],
                quiz_list=merged_quiz,
            )
            update_snapshot(phone, session_id, quizList=merged_quiz)
            return {
                "courseHtml": str(course_path),
                "videoUrl": "",
                "stageDone": {"assemble": True},
            }
        except Exception as exc:  # 读写失败落到独立测验页
            logger.warning("历史课件追加测验失败，改为独立测验页：%s", exc)

    # 2. 无历史课件：生成独立测验页并新建记录
    uid = uuid4().hex
    course_html = _build_quiz_only_page(topic, quiz_list, theme)
    course_path = video_dir / f"{uid}.html"
    course_path.write_text(course_html, encoding="utf-8")
    await _save_course_record(
        phone,
        course_id=uid,
        topic=f"{topic} · {localized('课后测验', 'Practice quiz')}",
        status="done",
        page_count=1,
        html_path=str(course_path),
        catalog_list=[],
        page_list=[],
        audio_list=[],
        quiz_list=quiz_list,
    )
    save_snapshot(
        phone,
        session_id,
        {
            "topic": topic,
            "catalogList": [],
            "pageList": [],
            "audioList": [],
            "quizList": quiz_list,
            "courseId": uid,
            "courseHtml": str(course_path),
        },
    )
    return {"courseHtml": str(course_path), "videoUrl": "", "stageDone": {"assemble": True}}


async def build_course_cover(pages: list[dict], course_id: str) -> tuple[str, str]:
    """把第一页 HTML 截成 PNG 并上传 OSS，返回 (公网 URL, 对象 key)。

    与左侧大纲缩略图一致：先去掉 script，避免脚本自动播放/交互影响截图。
    OSS 未配置时直接跳过；截图或上传任一失败都重试 2 次（共 3 次），
    全部失败返回空串，调用方照常生成课件。
    """
    first = pages[0] if pages else {}
    html = _SCRIPT_RE.sub("", str(first.get("htmlpage") or "")).strip()
    if not html or not str(course_id or "").strip() or not oss_enabled():
        return "", ""

    from app.tools.htmlCheck import html_to_screenshot

    for attempt in range(1, _COVER_ATTEMPTS + 1):
        try:
            png, _metrics = await html_to_screenshot(
                html,
                viewport=_COVER_VIEWPORT,
                full_page=False,
                timeout=_COVER_TIMEOUT,
            )
            url, key = await asyncio.to_thread(upload_cover_bytes, png, course_id)
            if url:
                return url, key
            logger.warning("课件封面上传失败（第 %s/%s 次）", attempt, _COVER_ATTEMPTS)
        except Exception as exc:
            logger.warning(
                "课件封面生成失败（第 %s/%s 次）：%s", attempt, _COVER_ATTEMPTS, exc
            )
        if attempt < _COVER_ATTEMPTS:
            await asyncio.sleep(_COVER_RETRY_DELAY * attempt)
    return "", ""


async def _save_course_record(phone: str, **fields) -> None:
    """写当前用户的课件资产库（to_thread 包裹同步 MySQL 调用），异常只记日志。"""
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        await asyncio.to_thread(
            lambda: course_db.save_course(phone, created_at=created_at, **fields)
        )
    except Exception:
        logger.warning("课件资产落库失败", exc_info=True)
