/**
 * 流程图页的前端增强：让已生成的课件也能「点击任意节点查看右侧详情」，
 * 而不必先点「上一步」退到那个节点。
 *
 * 注入脚本只依赖流程图 HTML 里的 widget-config 与详情面板 id，
 * 不碰 revealedCount / 节点显隐，因此不会干扰原有的上一步/下一步逻辑。
 */

const ENHANCE_JS = `(function () {
  var configEl = document.getElementById('widget-config');
  if (!configEl) return;
  var config;
  try { config = JSON.parse(configEl.textContent || '{}'); } catch (e) { return; }
  var nodeMap = {};
  (config.nodes || []).forEach(function (n) { nodeMap[n.id] = n; });
  var panel = document.getElementById('diagram-detail-body') ||
              document.getElementById('detailList');
  var titleEl = document.getElementById('diagram-detail-title') ||
                document.getElementById('detailTitle');
  var iconEl = document.getElementById('detailIcon');
  var descEl = document.getElementById('detailDesc');
  var elements = document.querySelectorAll('[id^="node-"]');
  if (!panel || !elements.length) return;
  var isList = panel.tagName === 'UL';
  elements.forEach(function (el) {
    if (el.__detailBound) return;
    el.__detailBound = true;
    el.style.cursor = 'pointer';
    el.addEventListener('click', function () {
      var id = el.id.replace(/^node-/, '');
      var data = nodeMap[id];
      if (!data) return;
      if (titleEl) titleEl.textContent = data.label || '';
      if (iconEl && data.icon) iconEl.textContent = data.icon;
      if (descEl && config.description) descEl.textContent = config.description;
      var raw = data.details;
      var lines = Array.isArray(raw) ? raw.slice() : String(raw || '').split(/\\n|<br\\s*\\/?>/i);
      lines = lines.filter(function (line) { return String(line).trim(); });
      if (isList) {
        panel.innerHTML = lines.map(function (line) {
          line = String(line);
          var at = line.indexOf('：');
          return at > 0
            ? '<li><span class="k">' + line.slice(0, at + 1) + '</span>' + line.slice(at + 1) + '</li>'
            : '<li>' + line + '</li>';
        }).join('');
      } else {
        panel.innerHTML = lines.map(function (line) {
          return '<div class="detail-line">' + line + '</div>';
        }).join('');
      }
      elements.forEach(function (n) { n.classList.remove('selected'); });
      el.classList.add('selected');
    });
  });
})();`

const MARKER_ID = '__maic_diagram_enhanced'

/** 给单个同源 iframe 注入增强脚本；幂等，跨域/非流程图页静默跳过。 */
export function enhanceDiagramFrame(frame: HTMLIFrameElement | null): void {
  try {
    const doc = frame?.contentDocument
    if (!doc || doc.getElementById(MARKER_ID)) return
    if (!doc.getElementById('widget-config')) return
    const style = doc.createElement('style')
    style.textContent = `
      [id^="node-"] text { font-size: 11px !important; }
      [id^="node-"] foreignObject div { white-space: normal !important;
        word-break: break-word !important; font-size: 13px !important; }
      #detailList, #diagram-detail-body { overflow-wrap: anywhere; word-break: break-word; }
    `
    doc.head?.appendChild(style)
    const script = doc.createElement('script')
    script.textContent = ENHANCE_JS
    doc.head?.appendChild(script)
    const marker = doc.createElement('div')
    marker.id = MARKER_ID
    marker.style.display = 'none'
    doc.body?.appendChild(marker)
  } catch {
    // 跨域文档拿不到时保持静默，不影响课件播放
  }
}

/** 给组装课件里的每一页 iframe 注入增强脚本。 */
export function enhanceDiagramPages(doc: Document): void {
  Array.from(doc.querySelectorAll<HTMLIFrameElement>('iframe.page')).forEach(enhanceDiagramFrame)
}
