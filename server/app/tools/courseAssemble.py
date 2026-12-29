"""把多页幻灯片 HTML 与逐页旁白音频组装成一份可独立播放的课件 HTML。

组装策略：
    - 每页都是完整 HTML 文档，这里原样塞进 <iframe srcdoc>，天然隔离各页样式与脚本，
      互不干扰（下期接 <video> 素材也无需改动组装逻辑）；
    - 可选课后练习同样作为一页 iframe 放在最后一页课件之后：播完自动进入，
      练习页停留等待作答，不再弹出确认按钮；
    - 旁白 mp3 已上传阿里云 OSS 时，HTML 只存公共读直链，体积不再随音频膨胀；
      OSS 未配置（本地开发）时回退旧的 base64 data URI 内嵌，课件仍可离线播放；
    - 播放控制是固定的原生 JS 模板（不经大模型）：播放/暂停切换，音频播完自动翻页，可手动上下页。

对外可用函数：
    build_course_html()  组装课件 HTML，返回完整文档字符串
"""

import base64
import json
import logging
import shutil
from html import escape
from pathlib import Path

from app.core.paths import user_audio_dir
from app.prompts.diagram_content import inject_diagram_enhance
from app.tools.audioOss import oss_enabled

logger = logging.getLogger(__name__)

# 缺旁白的页在播放时的兜底停留毫秒数
EMPTY_PAGE_MS = 8000

_PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>{{TITLE}}</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html { min-height: 100%; }
  body { display: flex; flex-direction: column; align-items: center;
         min-height: 100vh; background: #242424; font-family: "PingFang SC", "Microsoft YaHei", system-ui, sans-serif; }
  .stage { position: relative; width: min(94vw, 1100px); aspect-ratio: 16 / 9; flex-shrink: 0; background: #000;
           border-radius: 12px; overflow: hidden; box-shadow: 0 24px 70px rgba(0, 0, 0, .45); }
  .page { position: absolute; inset: 0; width: 100%; height: 100%; border: 0; display: none; }
  .page.active { display: block; }
  .controls { display: flex; flex-shrink: 0; align-items: center; gap: 14px; margin-top: 18px; color: #eee; }
  .controls button { background: #EC6520; color: #fff; border: 0; border-radius: 8px;
                     padding: 10px 24px; font-size: 15px; cursor: pointer; }
  .controls button:disabled { opacity: .4; cursor: not-allowed; }
  #pageNum { font-size: 14px; letter-spacing: 1px; }
</style>
</head>
<body>
  <div class="stage">
{{PAGES}}
<!-- QUIZ_PAGE_START -->
{{QUIZ_PAGE}}
<!-- QUIZ_PAGE_END -->
  </div>
  <div class="controls">
    <button id="prev">上一页</button>
    <button id="start">播放</button>
    <button id="next">下一页</button>
    <span id="pageNum">1 / 1</span>
  </div>
  <audio id="player" preload="auto"></audio>
  <script>
(function () {
  var pages = Array.prototype.slice.call(document.querySelectorAll('.page'));
  var quizPage = document.querySelector('.page[data-quiz-page="1"]');
  var quizIndex = quizPage ? pages.indexOf(quizPage) : -1;
  // 供练习页判断是否已有播放器接管 quiz-mode，老课件则需要练习页自己兼容
  window.__courseQuizPage = quizIndex >= 0;
  var player = document.getElementById('player');
  var pageNum = document.getElementById('pageNum');
  var prevBtn = document.getElementById('prev');
  var nextBtn = document.getElementById('next');
  var startBtn = document.getElementById('start');
  var idx = 0;
  var segIdx = 0;
  var loadedSrc = '';   // player 当前加载的音频地址（'' 表示未加载）
  var timer = null;     // 无音频页的自动翻页计时器
  var timerEnd = 0;     // 计时器计划触发的时间戳，暂停时用它算剩余停留
  var remaining = 0;    // 无音频页暂停后剩余的停留毫秒
  var playing = false;
  var autoPlay = true;  // 关闭后本页讲完即停，不再翻页
  var rate = 1;
  var volume = 1;

  function pageMs(i) {
    return parseFloat(pages[i].getAttribute('data-duration')) * 1000 || {{EMPTY_MS}};
  }

  // 把每页统一抽象成段队列：新课件读 data-segments，老课件把 data-audio 包成单段
  function readSegments(p, i) {
    var raw = p.getAttribute('data-segments');
    if (raw) {
      try {
        var arr = JSON.parse(raw);
        if (Array.isArray(arr) && arr.length) {
          var list = arr.filter(function (s) { return s && typeof s === 'object'; })
            .map(function (s) {
              return { t: String(s.t || ''), a: String(s.a || ''), d: parseFloat(s.d) || 0 };
            });
          if (list.length) return { segmented: true, list: list };
        }
      } catch (e) {
        console.warn('课件分段数据解析失败，回退整页音频', e);
      }
    }
    return {
      segmented: false,
      list: [{ t: '', a: p.getAttribute('data-audio') || '', d: pageMs(i) / 1000 }]
    };
  }

  var pageSegments = pages.map(function (p, i) { return readSegments(p, i); });

  // 向当前页 iframe 转发 widget 消息：流程图页据此重置或推进节点
  function postToActivePage(data) {
    var frame = pages[idx];
    if (frame && frame.contentWindow) {
      try { frame.contentWindow.postMessage(data, '*'); } catch (e) {}
    }
  }

  // 流程图页：按当前朗读段推进到对应的 revealOrder 节点
  function revealForSegment(i, s) {
    var frame = pages[i];
    if (!frame || String(frame.getAttribute('data-page-kind') || '') !== 'diagram') return;
    try {
      var doc = frame.contentDocument;
      if (!doc) return;
      var cfg = doc.getElementById('widget-config');
      var parsed = JSON.parse(cfg ? (cfg.textContent || '{}') : '{}');
      var order = Array.isArray(parsed.revealOrder)
        ? parsed.revealOrder
        : (parsed.nodes || []).map(function (n) { return n.id; });
      var nodeId = order[s];
      if (nodeId != null) {
        postToActivePage({ type: 'REVEAL_ELEMENT', target: '#node-' + String(nodeId) });
      }
    } catch (e) {}
  }

  function clamp(value, min, max) {
    var n = parseFloat(value);
    return isFinite(n) ? Math.min(max, Math.max(min, n)) : min;
  }

  function applyAudioSettings() {
    player.playbackRate = rate;
    player.volume = volume;
  }

  // 自动翻页入口：整页段播完与无音频页定时结束都走这里
  function advance() {
    if (!autoPlay) { stop(); return; }
    // 练习页是最后一页：停留等待作答，不再自动翻页
    if (quizIndex >= 0 && idx === quizIndex) { stop(); return; }
    play(idx + 1);
  }

  function render() {
    pages.forEach(function (p, i) { p.classList.toggle('active', i === idx); });
    pageNum.textContent = (idx + 1) + ' / ' + pages.length;
    prevBtn.disabled = (idx === 0);
    nextBtn.disabled = (idx === pages.length - 1);
    // 父页面据此把底部控制区切成「重新观看」
    document.body.classList.toggle('quiz-mode', quizIndex >= 0 && idx === quizIndex);
  }

  function syncBtn() { startBtn.textContent = playing ? '暂停' : '播放'; }

  function schedule(ms) {
    timerEnd = Date.now() + ms;
    timer = setTimeout(advance, ms);
  }

  // 从第 i 页的第 s 段开始播放，段播完自动接本页下一段，页末再走 advance()
  function playPageSegment(i, s) {
    if (i < 0 || i >= pages.length) {
      stop();
      // 旧课件没有练习页时，自然播完最后一页仍通知外部（兼容旧片段）
      if (i >= pages.length && pages.length > 0 && quizIndex < 0) {
        document.dispatchEvent(new CustomEvent('course:finished'));
      }
      return;
    }
    var pageChanged = (idx !== i);
    idx = i;
    var info = pageSegments[i];
    var segs = info ? info.list : [];
    segIdx = segs.length ? Math.max(0, Math.min(segs.length - 1, parseInt(s, 10) || 0)) : -1;
    render();
    // 切到流程图页时从第 1 步重新揭示，避免回到旧进度
    if (pageChanged) postToActivePage({ type: 'RESET_DIAGRAM' });
    player.pause();
    clearTimeout(timer); timer = null;
    remaining = 0;
    if (quizIndex >= 0 && i === quizIndex) {
      // 练习页无旁白、不计时：保持画面等待作答
      loadedSrc = '';
      playing = false;
      syncBtn();
      return;
    }
    var seg = segIdx >= 0 ? segs[segIdx] : null;
    var audio = seg ? seg.a : '';
    if (seg && info.segmented) revealForSegment(i, segIdx);
    if (audio) {
      player.src = audio;
      loadedSrc = audio;
      applyAudioSettings();
      player.play().catch(function () {});
    } else {
      loadedSrc = '';
      schedule(seg ? (parseFloat(seg.d) * 1000 || {{EMPTY_MS}}) : pageMs(i));
    }
    playing = true;
    syncBtn();
  }

  // 从第 i 页开头完整播放（切页、自动翻页、重新播放都走这里）
  function play(i) { playPageSegment(i, 0); }

  // 单段音频播完：段队列还有下一段则续播，否则自动翻页
  function onSegmentEnded() {
    var info = pageSegments[idx];
    if (info && info.segmented && segIdx + 1 < info.list.length) {
      playPageSegment(idx, segIdx + 1);
    } else {
      advance();
    }
  }

  // 暂停：音频挂起；无音频页记下剩余停留时间，恢复时续上
  function stop() {
    player.pause();
    if (timer !== null) {
      clearTimeout(timer);
      remaining = Math.max(0, timerEnd - Date.now());
      timer = null;
    }
    playing = false;
    syncBtn();
  }

  // 播放/暂停切换：暂停后继续则从断点续播，不重头开始
  function toggle() {
    if (playing) { stop(); return; }
    if (!pages.length) return;
    if (quizIndex >= 0 && idx === quizIndex) return;
    var info = pageSegments[idx];
    var seg = info && segIdx >= 0 ? info.list[segIdx] : null;
    var audio = seg ? seg.a : '';
    if (audio) {
      if (loadedSrc !== audio || player.ended) { playPageSegment(idx, segIdx); return; }
      player.play().catch(function () {});
    } else {
      schedule(remaining || (seg ? (parseFloat(seg.d) * 1000 || {{EMPTY_MS}}) : pageMs(idx)));
    }
    playing = true;
    syncBtn();
  }

  player.addEventListener('ended', onSegmentEnded);
  startBtn.addEventListener('click', function () { toggle(); });
  prevBtn.addEventListener('click', function () { play(idx - 1); });
  nextBtn.addEventListener('click', function () { play(idx + 1); });

  // 父页面大纲直接跳页：只切画面并停止音频，是否续播由父页面按跳转前状态决定
  function goTo(i) {
    var next = parseInt(i, 10);
    if (!isFinite(next) || !pages.length) return;
    next = Math.max(0, Math.min(pages.length - 1, next));
    player.pause();
    clearTimeout(timer); timer = null;
    remaining = 0;
    loadedSrc = '';
    segIdx = 0;
    var pageChanged = (idx !== next);
    idx = next;
    render();
    if (pageChanged) postToActivePage({ type: 'RESET_DIAGRAM' });
    playing = false;
    syncBtn();
  }

  render();
  syncBtn();

  // 父页面通过同源 iframe 调用，统一控制自动播放 / 倍速 / 音量 / 跳页 / 段点播
  window.__coursePlayer = {
    setAutoPlay: function (value) { autoPlay = !!value; },
    setRate: function (value) { rate = clamp(value || 1, 0.25, 4); applyAudioSettings(); },
    setVolume: function (value) { volume = clamp(value || 0, 0, 1); applyAudioSettings(); },
    goTo: goTo,
    // 仅在当前页内跳段并从该段播到页尾；老课件无分段时静默返回 false
    playSegment: function (s) {
      var info = pageSegments[idx];
      if (!info || !info.segmented) return false;
      playPageSegment(idx, s);
      return true;
    },
    getState: function () {
      var info = pageSegments[idx];
      return {
        page: idx,
        seg: (info && info.segmented) ? segIdx : -1,
        playing: playing,
        segCount: (info && info.segmented) ? info.list.length : 0
      };
    },
    // 流程图专用：推进到指定节点，或重置到第 1 步
    revealNode: function (id) {
      postToActivePage({ type: 'REVEAL_ELEMENT', target: '#node-' + String(id) });
    },
    resetDiagram: function () { postToActivePage({ type: 'RESET_DIAGRAM' }); }
  };

  // 外部（父页面）也可直接向课件 postMessage 下发 widget 动作
  window.addEventListener('message', function (e) {
    if (!e.data || typeof e.data !== 'object') return;
    if (e.data.type === 'REVEAL_ELEMENT' || e.data.type === 'RESET_DIAGRAM') {
      postToActivePage(e.data);
    }
  });

  // 重新观看：从第一页重播（前端底部「重新观看」按钮派发该事件）
  document.addEventListener('course:rewatch', function () { play(0); });
})();
  </script>
</body>
</html>
"""


def _audio_data_uri(path: str | Path) -> str:
    """把 mp3 文件读成 base64 data URI；文件不存在或读失败返回空串。"""
    p = Path(path)
    if not p.is_file():
        return ""
    try:
        encoded = base64.b64encode(p.read_bytes()).decode("ascii")
    except OSError as exc:
        logger.warning("音频读取失败，该页将无旁白：%s（%s）", p, exc)
        return ""
    return "data:audio/mpeg;base64," + encoded


def build_quiz_page_frame(quiz_html: str) -> str:
    """把练习页文档包成课件舞台里的最后一页 iframe；无练习内容时返回空串。"""
    if not quiz_html or not quiz_html.strip():
        return ""
    srcdoc = escape(quiz_html, quote=True)
    return (
        '<iframe class="page quiz-page" data-quiz-page="1" data-ind="0" '
        'data-duration="0" srcdoc="{}"></iframe>'.format(srcdoc)
    )


def build_course_html(
    topic: str,
    pages: list[dict],
    audios: list[dict],
    quiz_html: str = "",
) -> str:
    """把页面与音频组装成一份可独立播放的课件 HTML。

    Args:
        topic: 课件主题，写入 <title>。
        pages: 页面列表，每项是 PageModule（含 ind / htmlpage）。
        audios: 音频列表，每项是 AudioModule（含 ind / audio_path / duration）。
        quiz_html: 可选的课后练习页完整 HTML；作为课件最后一页追加。

    Returns:
        str: 完整课件 HTML 文档。缺音频的页由播放 JS 按 data-duration 兜底自动翻页。
    """
    audio_by_ind = {int(a.get("ind") or 0): a for a in audios}

    def _resolve_uri(url: str, local_path: str) -> str:
        """OSS 直链优先；OSS 启用但上传失败返回空；否则回退本地 base64。"""
        if url:
            return url
        if oss_enabled():
            return ""
        return _audio_data_uri(local_path)

    frames: list[str] = []
    for index, page in enumerate(pages):
        ind = int(page.get("ind") or index + 1)
        audio = audio_by_ind.get(ind, {})
        duration = float(audio.get("duration") or 0)
        segments_raw = audio.get("segments") if isinstance(audio, dict) else None
        segments_payload: list[dict] = []
        if isinstance(segments_raw, list) and segments_raw:
            for seg in segments_raw:
                if not isinstance(seg, dict):
                    continue
                seg_uri = _resolve_uri(
                    str(seg.get("audio_url") or "").strip(),
                    seg.get("audio_path") or "",
                )
                segments_payload.append({
                    "t": str(seg.get("context") or ""),
                    "a": seg_uri,
                    "d": float(seg.get("duration") or 0),
                })
            duration = sum(float(seg.get("d") or 0) for seg in segments_payload)

        if segments_payload:
            # 新课件：写分段数据（JSON 转义后放进属性），不再重复写 data-audio
            audio_attr = 'data-segments="{}"'.format(
                escape(json.dumps(segments_payload, ensure_ascii=False, separators=(",", ":")), quote=True)
            )
        else:
            # 老课件：沿用整页单段 data-audio
            uri = _resolve_uri(
                str(audio.get("audio_url") or "").strip(),
                audio.get("audio_path") or "",
            )
            if oss_enabled() and not uri:
                duration = 0
            audio_attr = 'data-audio="{}"'.format(escape(uri, quote=True))

        page_html = str(page.get("htmlpage") or "")
        page_kind = (
            "diagram"
            if str(page.get("pageKind") or "").strip().lower() == "diagram"
            else ""
        )
        # 旧课件可能没有 pageKind，按 HTML 特征识别流程图并补注入点击详情兜底
        if page_kind == "diagram" or (
            'id="widget-config"' in page_html and "revealOrder" in page_html
        ):
            page_html = inject_diagram_enhance(page_html)
        srcdoc = escape(page_html, quote=True)
        frames.append(
            '<iframe class="page" data-ind="{}" data-duration="{:.2f}" {} '
            'data-page-kind="{}" srcdoc="{}"></iframe>'.format(
                ind, duration, audio_attr, escape(page_kind, quote=True), srcdoc
            )
        )

    return (
        _PAGE_TEMPLATE
        .replace("{{TITLE}}", escape(str(topic)))
        .replace("{{PAGES}}", "\n".join(frames))
        .replace("{{QUIZ_PAGE}}", build_quiz_page_frame(quiz_html))
        .replace("{{EMPTY_MS}}", str(EMPTY_PAGE_MS))
    )


def cleanup_audio_outputs(phone: str) -> None:
    """删除当前用户的中间音频目录（音频已上传 OSS 或已内嵌，本地副本不再需要）。

    只清理该用户自己的目录，避免 A 用户生成时删掉 B 用户正在用的音频。
    清理失败只记日志，不影响已生成的课件。
    """
    audio_dir = user_audio_dir(phone)
    if not audio_dir.exists():
        return
    try:
        shutil.rmtree(audio_dir)
    except OSError as exc:
        logger.warning("音频目录清理失败：%s（%s）", audio_dir, exc)
