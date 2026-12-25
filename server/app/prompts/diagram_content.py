"""流程图页面（diagram）的生成提示词。

移植自 OpenMAIC 的 diagram-content 模板：让模型输出一份自包含的 HTML 文档，
内含 SVG 节点、箭头、上一步/下一步按钮与「逐步揭示」脚本。产物直接存入
PageModule.htmlpage，由 MAIC 现有的 srcdoc iframe 通道渲染，无需新增组件。
"""

DIAGRAM_CONTENT_PROMPT = """你是 MAIC 的课件前端，负责把一页口播讲稿画成一张可以逐步揭示的交互式流程图。

输出要求：只输出一个完整的 HTML 文档（以 <!DOCTYPE html> 或 <html> 开头、</html> 结尾），
不要任何解释文字，不要 markdown 代码块围栏。文档必须自包含：内联 <style> 与 <script>，
不引用任何外链字体、图片或脚本。

## 一、数据契约

在文档里嵌入一段配置（供平台解析步骤顺序）：

<script type="application/json" id="widget-config">
{
  "type": "diagram",
  "diagramType": "flowchart",
  "description": "一句话说明这张图讲什么",
  "nodes": [
    { "id": "n1", "label": "节点标题", "icon": "🎯", "details": "该节点的角色、动作、输出、渠道等要点，用换行分隔" }
  ],
  "edges": [
    { "from": "n1", "to": "n2", "label": "下一步" }
  ],
  "revealOrder": ["n1", "n2", "n3"]
}
</script>

约束：
1. nodes 的 id 必须唯一，且用简短英文或数字（如 n1、step2）；label 用中文，8 字以内；
2. edges 连接已存在的节点，流程图中每个节点都要连上边（不能有孤立节点）；
3. revealOrder 列出全部节点 id，顺序就是「上一步/下一步」的揭示顺序；
4. details 必须从本页讲稿提炼，不要照抄整句，每行一个要点（如「角色：用户」「动作：提交订单」）。

## 二、视觉规范

1. 画布：宽度 100%、高度 100vh，背景深色 #151922，页面居中，禁止纵向滚动条；
2. 顶部一行标题：课程名（用输入里的整套课件主题原文）+ 本页标题；
3. 右上角固定一个步骤徽标：文字格式为「当前步骤 (x/n)：节点标题」，随揭示实时更新；
4. 节点：白色/浅色圆角卡片，深色描边，居中图标与标签；默认未揭示的节点隐藏；
   节点标签必须用 <foreignObject> 承载 HTML <div>，设置 white-space: normal、
   word-break: break-word、font-size: 13px、line-height: 1.35，让长文字自动换行；
   严禁用 <text> 写可能超过 8 个字的标签（会溢出卡片边界）；
   节点宽度按标签长度取 160~220px、高度 60~90px，连线端点按实际尺寸计算；
5. 连线：带箭头的浅灰或彩色路径，连接两个节点的边缘（不要穿进节点内部）；
   连线标签放在线段中点上方，字体 11px，不得压在节点卡片上；
6. 侧边详情面板：必须用固定结构
   <aside id="diagram-details"><h3 id="diagram-detail-title"></h3><div id="diagram-detail-body"></div></aside>，
   显示所选节点的 details，浅色文字、分点排版，每行写成 <div class="detail-line">…</div>，窄屏时可折叠；
7. 底部控制条：「上一步」「下一步」两个按钮 + 步骤进度文字，位于画布底部居中。

## 三、SVG 结构与连线

定位与动画必须分层，否则节点会抖动：

<!-- 外层 <g> 只负责位置，永远不要给它加 CSS transform -->
<g id="node-n1" class="node" transform="translate(320, 180)">
  <!-- 内层 <g> 才承载 hover / active 动画 -->
  <g class="node-body">
    <rect x="-90" y="-35" width="180" height="70" rx="12"></rect>
    <text text-anchor="middle" dy="6">节点标题</text>
  </g>
</g>

正确：.node:hover .node-body { transform: translateY(-4px); }
错误：.node:hover { transform: translateY(-4px); }   ← 会覆盖 translate 属性，节点跳回原点

连线端点按节点中心计算，节点的 translate 就是它的中心：

const NODE_WIDTH = 180, NODE_HEIGHT = 70, ARROW_OFFSET = 10;
function getEdgePoints(from, to) {
  const dx = to.x - from.x, dy = to.y - from.y;
  let sx, sy, ex, ey;
  if (Math.abs(dy) > Math.abs(dx)) {
    sx = from.x; sy = dy > 0 ? from.y + NODE_HEIGHT/2 : from.y - NODE_HEIGHT/2;
    ex = to.x; ey = dy > 0 ? to.y - NODE_HEIGHT/2 - ARROW_OFFSET : to.y + NODE_HEIGHT/2 + ARROW_OFFSET;
  } else {
    sx = dx > 0 ? from.x + NODE_WIDTH/2 : from.x - NODE_WIDTH/2; sy = from.y;
    ex = dx > 0 ? to.x - NODE_WIDTH/2 - ARROW_OFFSET : to.x + NODE_WIDTH/2 + ARROW_OFFSET; ey = to.y;
  }
  return `M ${sx} ${sy} L ${ex} ${ey}`;
}

## 四、逐步揭示状态机（必须严格遵守的绑定名）

在普通（非 module）<script> 的顶层声明以下绑定，按钮与消息监听都要复用它们：

1. const revealOrder —— 从 widget-config 的 revealOrder 读取；若缺失则用 nodes 的 id 顺序；
2. let revealedCount = 1 —— 当前已揭示的节点数，从 1 开始；
3. function renderStep() —— 根据 revealedCount 显示前 N 个节点与相关连线，更新步骤徽标、
   详情面板、上一步/下一步按钮的 disabled 状态；
4. 点「下一步」时 revealedCount = Math.min(revealedCount + 1, revealOrder.length) 后调用 renderStep()；
   点「上一步」时 revealedCount = Math.max(revealedCount - 1, 1) 后调用 renderStep()；
5. 页面加载时调用一次 renderStep()，保证首节点可见；
6. 只有 renderStep() 可以改节点的 hidden / display / opacity；消息处理器里不要直接写这些样式，
   否则「上一步」无法把节点重新藏起来；
7. 点击节点查看详情（必须实现）：给每个节点组绑定 click 事件，点击任意节点时：
   - 把详情面板的 #diagram-detail-title 设为该节点 label，#diagram-detail-body 逐行写入该节点 details；
   - 该节点加 .selected 类高亮，其他节点移除 .selected；
   - 不改变 revealedCount，步骤进度保持原样（即使当前是最后一步，点前面的节点也能看解释）；
   - 若点击的是尚未揭示的节点，先把 revealedCount 推进到该节点再更新详情；
   按钮只控制揭示进度，点击节点只切换详情面板内容，二者互不影响。

## 五、消息监听（平台驱动，必须注册）

平台可能向 iframe 发送以下消息，文档末尾必须注册监听器；其中旁白用 REVEAL_ELEMENT
指向「#node-{id}」来推进节点：

function revealThroughNode(id) {
  const index = revealOrder.indexOf(id);
  if (index >= 0 && index + 1 > revealedCount) {
    revealedCount = index + 1;
    renderStep();
  }
}
function targetNodeId(target) {
  const id = String(target || '').replace(/^#node-/, '');
  return revealOrder.includes(id) ? id : null;
}
function showTarget(target) {
  const nodeId = targetNodeId(target);
  if (nodeId) revealThroughNode(nodeId);
  try { return document.querySelector(target); } catch { return null; }
}
window.addEventListener('message', function (event) {
  const data = event.data || {};
  const el = data.target ? showTarget(data.target) : null;
  switch (data.type) {
    case 'REVEAL_ELEMENT':
      if (el && !targetNodeId(data.target)) {
        el.removeAttribute('hidden'); el.classList.remove('hidden');
        el.style.display = ''; el.style.opacity = '1';
      }
      break;
    case 'HIGHLIGHT_ELEMENT':
      if (el) {
        el.style.outline = '3px solid rgba(139, 92, 246, .8)';
        el.style.outlineOffset = '4px';
        setTimeout(function () { el.style.outline = ''; el.style.outlineOffset = ''; }, 3000);
      }
      break;
    case 'SET_WIDGET_STATE':
      if (data.state) {
        Object.keys(data.state).forEach(function (key) {
          if (data.state[key]) revealThroughNode(key);
        });
      }
      break;
    case 'RESET_DIAGRAM':
      // 外播放器翻回本页时重置到第 1 步，重新逐步揭示
      revealedCount = 1;
      renderStep();
      break;
  }
});

节点 id 约定：SVG 节点组必须写成 id="node-{id}"（{id} 与配置里的 id 完全一致），
这样 REVEAL_ELEMENT 才能按 #node-{id} 找到它。

## 六、输出前自检

- 首个节点默认可见，其余节点隐藏；
- 每一步点「下一步」只多揭示一个节点，点「上一步」会重新隐藏；
- 步骤徽标与详情面板同步更新；
- 点击任意已揭示节点都能在右侧详情面板看到对应解释，且步骤数字不变；
- 所有节点都有 id="node-xxx"，每个节点都连了边；
- 节点文字自动换行，没有一行文字超出白色卡片边界；
- 没有 CSS transform 覆盖 SVG transform 导致节点移位；
- 文档可直接在浏览器打开，无脚本报错。"""


def build_diagram_user_prompt(
    topic: str,
    module: dict,
    total: int,
    theme: dict | None = None,
) -> str:
    """组装流程图页的 user prompt。

    Args:
        topic: 整套课件主题（标题必须用原文）。
        module: 大纲模块，含 ind / title / context / summary。
        total: 总页数，用于副标题。
        theme: 用户所选样式；仅取强调色做节点点缀，不覆盖深色画布规范。
    """
    titles = [str(title).strip() for title in (module.get("title") or []) if str(title).strip()]
    scripts = [
        str(script).strip()
        for script in (module.get("context") or [])
        if str(script).strip()
    ]
    points = "\n".join(
        f"{i}. {title}：{script}"
        for i, (title, script) in enumerate(zip(titles, scripts), 1)
    )
    summary = str(module.get("summary") or "").strip()
    diagram_title = str(module.get("diagramTitle") or "").strip()
    accent = ""
    if isinstance(theme, dict):
        colors = theme.get("previewColors") or {}
        accent = str(colors.get("accent") or colors.get("primary") or "").strip()

    parts = [
        f"整套课件主题（页面顶部课程名必须使用原文，不可改写或缩窄）：{topic}",
        f"本页是第 {module.get('ind', 1)} 页，共 {total} 页。",
        (
            f"主管指定的完整流程标题（页面主标题必须用原文）：{diagram_title}"
            if diagram_title
            else "页面主标题概括本页流程。"
        ),
        f"本页简介：{summary or '（无）'}",
        f"本页流程节点（标题与说明一一对应，由主管根据原流程页内容提炼，必须全部画进图里、不得删减）：\n{points or '（无）'}",
        "",
        "请据此画一张流程图：",
        f"1. 上面的 {len(titles)} 个节点必须一个不漏地画出来，节点顺序与列表顺序一致；节点数量不受常见上限限制；",
        "2. 节点标题用上面的标题原文，details 用对应说明提炼成 2~4 行要点，不要遗漏任何节点；",
        "3. 边按节点顺序首尾相连；若说明里明显是分支结构，可用 decision 节点分叉，但仍保证所有节点连通；",
        "4. 步骤徽标格式严格用「当前步骤 (x/n)：节点标题」，n 等于节点总数；",
        "5. 页面文字是对说明的提炼，不要照抄整句，不要出现「那么」「接下来」这类口播连接词。",
    ]
    if accent:
        parts.append(f"可选用用户主题强调色 {accent} 点缀箭头与高亮，但画布仍保持深色。")
    return "\n".join(parts)


# 兜底增强：注入到生成的流程图 HTML 中。
# 模型可能漏掉「点击节点切换详情」或让节点文字溢出，这段脚本只依赖约定的
# widget-config / #diagram-detail-body / #diagram-detail-title，不碰揭示状态，
# 因此不会与模型自己实现的按钮逻辑冲突。
DIAGRAM_ENHANCE_HTML = """
<style>
  [id^="node-"] text { font-size: 11px !important; }
  [id^="node-"] foreignObject div { white-space: normal !important;
    word-break: break-word !important; overflow-wrap: anywhere !important;
    font-size: 13px !important; line-height: 1.35 !important; text-align: center; }
  #diagram-detail-body, #detailList { overflow-wrap: anywhere; word-break: break-word; }
  .detail-line { margin: 6px 0; line-height: 1.5; }
  [id^="node-"].selected rect { stroke: #8B5CF6; stroke-width: 3; }
</style>
<script>
(function () {
  function enhance() {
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
        var lines = Array.isArray(raw)
          ? raw.slice()
          : String(raw || '').split(/\\n|<br\\s*\\/?>/i);
        lines = lines.filter(function (line) { return String(line).trim(); });
        if (isList) {
          panel.innerHTML = lines.map(function (line) {
            line = String(line);
            var at = line.indexOf('：');
            if (at > 0) {
              return '<li><span class="k">' + line.slice(0, at + 1) + '</span>' +
                     line.slice(at + 1) + '</li>';
            }
            return '<li>' + line + '</li>';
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
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', enhance);
  } else {
    enhance();
  }
})();
</script>
"""


def inject_diagram_enhance(html: str) -> str:
    """把兜底增强脚本注入流程图 HTML 的 </body>（或 </html>）之前。幂等。"""
    if "__detailBound" in html:
        return html
    lower = html.lower()
    if "</body>" in lower:
        at = lower.rfind("</body>")
    elif "</html>" in lower:
        at = lower.rfind("</html>")
    else:
        return html
    return html[:at] + DIAGRAM_ENHANCE_HTML + "\n" + html[at:]
