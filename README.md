# 壁画清理前后对照 · 三对地标仿射配准台

一个 Flask + 原生 Canvas/JS 的网页工具，供修复师沿可拖动的分界线对照同一幅壁画
清理前（图1 / A）与清理后（图2 / B）的两张 PNG：

- 打开两张 PNG（本地上传，Flask 接收并校验 PNG 头、解析尺寸后提供同源访问；
  上传接口不可用时前端自动回退到本地 ObjectURL）。
- 在两图上按编号点选 **三对相同地标**，自动求解唯一可逆的二维仿射变换
  `F: 图2(B) 像素坐标 → 图1(A) 像素坐标`（3 对恰定 6 个自由度，带部分主元高斯消元；
  三点共线/重合/行列式为 0 一律判为不可确定可逆配准）。
- 单一视窗支持：滚轮以光标为中心缩放、拖拽平移、拖动分界线握柄或滑杆移动分界线；
  分界线两侧分别裁切显示图1（左）与图2（右），图片未覆盖的区域显示棋盘格留空。
- **两张图都能以原始朝向作为底图**（视图只有均匀缩放+平移，绝不旋转/翻转）。
- **换底图重锚定规则**（本工具的核心契约，`static/js/view.js`）：
  切换底图时，用两个约束反解新视图 `S = k·P + t`：
  1. 分界线中点 `D=(d, H/2)` 在切换前后指向墙上同一个物理点
     （经 `F` / `F⁻¹` 在两套像素坐标系间换算）；
  2. 第 1、2 对地标在屏幕上的距离保持不变，据此定 `k' = k·|a₁−a₂| / |b₁−b₂|`，
     再由约束 1 定平移 `t' = D − k'·P'`。
  切回原底图是精确可逆的视图往返。
- **重选地标不改变底图视野**：清空/撤销/重新点选都不会触碰当前视图。
- **配准失败沿用旧结果**：新的三对地标退化（共线、重合、奇异）时，
  不更新当前生效的 `F` 与有效地标对，界面红色提示“已沿用上一组有效配准”；
  没有历史有效配准时提示重新点选。随后换底图仍以最近一组有效地标为准。
- **换图（照片替换）契约**（`static/js/app.js`，本次修复重点）：
  - 加载期间不锁定任何控件：原对照、缩放/平移、地标点选与撤销都可继续操作，
    两侧各自独立加载、互不阻塞。
  - 每侧维护单调递增的选图令牌：**同一侧以最后一次选图为准**，先选但晚到的
    结果检测到令牌过期后静默丢弃——不替换状态、不弹 toast、不改状态栏。
  - 新照片**成功解码后才替换**该侧照片；替换时清掉该侧地标及其撤销记录
    （`clickLog` 中该侧条目），保留另一侧地标；旧仿射配准、有效地标对与
    换底图误差读数一并失效（`affineBA/effectivePairs/invariant` 置空，状态回 idle）。
  - 替换**非底图**照片时保持当前视野分毫不差；替换**当前底图**照片时对新图
    重新「适应窗口」；工作区第一张图自动成为底图并适应窗口。
  - 换图后**首次**配准失败时保持“未配准”（无旧配准可沿用）；同一对图重选
    地标失败时仍沿用上次有效配准（原有回退规则不变）。
  - 加载（含上传失败后的本地 ObjectURL 兜底解码）失败时保留当时的照片与
    全部操作成果，仅给出错误提示；过期失败不弹任何提示。
  - 「载入示例壁画」是**原子批次**：两张图都解码成功才一起替换；期间若再次
    点示例或任一侧又手动选图、或任一张失败，本次示例整体不生效（一张都不换）。
- 内置「载入示例壁画」：`samples/` 下是脚本生成的一对带精确 fiducial 地标的
  合成壁画（`tools/make_samples.py`，纯标准库可再生成），`samples/manifest.json`
  记录地标整数坐标与标称仿射，便于人工与自动化核对。

## 用 Docker Compose 启动（交付方式）

```bash
cd /workspace        # 本项目根目录（含 docker-compose.yml）
docker compose up --build
# 浏览器打开 http://localhost:8000
```

- 容器内 Flask 监听 `0.0.0.0:8000`，宿主机映射 `8000:8000`。
- 上传图片保存在命名卷 `mural-data`（容器内 `/data/uploads`）。
- 自带 `/healthz` 健康检查；可用 `docker compose logs -f` 看日志，
  `docker compose down` 停止（加 `-v` 会删除上传卷）。
- 若宿主机 8000 端口被占用：`HOST_PORT=8010 docker compose up --build`
  后访问 `http://localhost:8010`（容器内仍监听 8000，由 Compose 做端口映射）。

## 本地直接运行（无需 Docker）

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python run.py            # http://localhost:8000
```

## 目录结构

```
Dockerfile / docker-compose.yml / requirements.txt
run.py                     # Flask 入口
app/
  server.py                # 路由：/、/healthz、/api/upload、/api/images/<id>、
                           #       /api/register、/api/samples、/samples/<name>
  registration.py          # 纯标准库仿射求解/退化判定（与 JS 同规则）+ PNG IHDR 解析
templates/index.html       # 单页界面
static/css/app.css
static/js/affine.js        # 仿射矩阵：求解/求逆/复合/退化判定（浏览器+Node 共用）
static/js/view.js          # 视图缩放平移、图像→屏幕矩阵链、换底图重锚定与不变量校验
static/js/app.js           # 状态机、Canvas 渲染、指针/滚轮/捏合、分界线、UI、window.__MURAL__
samples/                   # 示例 before.png / after.png / manifest.json
tools/make_samples.py       # 示例图生成器（纯标准库）
tests/test_geometry.js     # Node 几何单元测试（node --test）
tests/test_backend.py       # 后端/API 单元测试（unittest + Flask test client）
tests/e2e_playwright.py     # Playwright 端到端自测（真实浏览器鼠标/上传/断言）
tests/e2e_swap_flow.py      # 换图契约端到端自测（乱序/示例原子性/失效与回退）
tests/shots/                # E2E 运行截图证据
```

## 自动化自测

```bash
# 1) 几何数学（9 项）
node --test tests/test_geometry.js

# 2) 后端与 API（11 项，需要 Flask）
python -m unittest tests.test_backend -v

# 3) 端到端（34 项断言，需要先启动服务；可选 Playwright + Chromium）
python run.py &            # 或 docker compose up
PLAYWRIGHT_BROWSERS_PATH=/path/to/pw-browsers \
LD_LIBRARY_PATH=/path/to/chromium-libs \
python tests/e2e_playwright.py

# 4) 换图契约端到端（46 项断言：乱序换图/示例失败与中断/地标与配准失效/
#    视野保持与适应窗口/配准回退/加载失败保留成果）
python tests/e2e_swap_flow.py
```

E2E 覆盖：真实文件上传两张 PNG、真实鼠标点击三对地标（强制槽位与“按分界线侧”
两种路由）、JS/Python 求解器对同一组点结果一致、配准成功状态、
A→B 与 B→A 换底图的两条不变量（分界中点墙点误差 <1e-4 px、前两地标屏距相对
误差 <1e-9、视图往返 <1e-6）、滚轮缩放、拖拽平移、分界线拖柄、清空保持视野与
旧配准、共线新地标失败后矩阵与有效对不变且出现沿用提示、失败后换底图仍满足
不变量、示例按钮流程；并检查浏览器无 pageerror。截图在 `tests/shots/`。

`tests/e2e_swap_flow.py` 覆盖换图修复（路由延迟/阻断模拟真实乱序与失败）：
同侧先慢后快两次选图时晚到结果不得覆盖最后选择、过期结果与提示一律作废、
两侧独立加载且加载中可继续点地标/缩放；示例必须两张都就绪才原子替换，
单张失败、加载中再次点示例或手动选图都会使整批示例作废且一张都不换；
成功换图只清该侧地标与撤销记录、保留另一侧、旧配准与误差读数失效；
换非底图保持视野（视图 JSON 完全相等）、换当前底图按 `fitView` 适应窗口；
换图后首次退化配准保持未配准、同一对图再退化则沿用上次有效配准；
完全失败的载入（上传 500 且本地解码也失败）保留原照片、地标与有效配准。

## 给自动化/辅助工具的钩子

页面暴露 `window.__MURAL__`（别名 `window.muralApp`）：

- `state`：实时状态（images、base、view、dividerFrac、marksA/B、affineBA、
  effectivePairs、reg、loading 等）。
- `loadSeq`：每侧单调选图令牌（`{a, b}`），`sampleGen()`：示例批次代际，
  用于核对“最后选图为准/过期批次作废”。
- `api.geometry.imageToScreen(slot,x,y)` / `screenToImage(slot,sx,sy)` /
  `canvasSize()` / `dividerMidScreen()`。
- `api.addMark(slot,x,y)`、`undoLast()`、`clearMarks()`、`switchBase('a'|'b')`、
  `setTargetMode('auto'|'a'|'b')`、`setDividerFrac(f)`、`zoomByCenter(f)`、
  `fitView()`、`loadSample()`。

关键 DOM 钩子均带 `data-testid`：`upload-a/upload-b`、`sample`、`base-a/base-b`、
`target-auto/target-a/target-b`、`zoom-in/zoom-out`、`fit-view`、`undo`、
`clear-marks`、`divider-range`、`divider`、`divider-handle`、`canvas`、
`reg-status`（`data-state=idle|ok|error|warn`）、`reg-message`、
`matrix-readout`、`invariant-readout`、`pair-list`、`status-line`、`toast`。

## 已实现 / 已测 / 未完成（交付说明）

**做成了什么**

- 完整 Flask 应用与 Docker Compose 交付（`docker compose up --build` 起在 8000）。
- 两张 PNG 上传/服务/尺寸解析 + 内置示例对；Canvas 高性能对照渲染，
  分界线裁切、棋盘格留空、DPR 适配、编号地标标记。
- 三对地标仿射配准（前后端各一份同规则实现，并有一致性测试）。
- 平移（拖拽/空格/触摸单指）、缩放（滚轮以光标为中心/按钮/双指捏合）、
  分界线（拖柄 + 滑杆 + 触摸）。
- 双底图原始朝向切换，严格实现“分界中点同墙点 + 前两地标屏距不变”的重锚定，
  并在侧栏实时显示误差读数。
- 重选地标视野不变；退化新地标保留上一组有效配准并有明确状态/提示。
- **换图修复（本轮）**：每侧独立单调令牌的“最后选图为准”竞态控制、
  成功才替换的原子提交、按侧清地标/撤销并保留另一侧、旧配准与误差读数
  统一失效、非底图换图保视野/底图换图适应窗口、示例双图原子批次
  （失败或被新选图打断则整批作废）、加载失败保留全部成果。

**实际测过什么（本沙箱内）**

- Node 几何测试 9/9 通过；Python 后端测试 11/11 通过。
- 真实 Chromium（Playwright）E2E 原套件 34/34 通过、无页面错误（回归验证）。
- 新增换图契约 E2E（`tests/e2e_swap_flow.py`）46/46 通过、无页面错误，
  覆盖：同侧乱序选图（先选慢、后选快，晚到结果不得覆盖）、过期结果无提示、
  两侧独立加载且加载中可点地标/缩放、示例单张失败与加载中被手动选图/再次
  点示例打断时整批作废、换图只清该侧地标与撤销记录（撤销三次只弹出另一侧
  的点）、旧仿射置空且误差读数显示失效、换非底图视图 JSON 完全相等、
  换当前底图视图精确等于 `fitView`、换图后首次退化保持未配准、同对图再退化
  沿用上次有效配准、上传与本地解码双失败时照片/地标/配准全部保留。
- 人工查看了 6 张关键截图，确认跨分界线地物（山顶、太阳、徽章、饰带、裂缝）
  精确衔接、换底图重锚与失败回退的视觉表现正确。
- Flask 路由用 curl/测试客户端验证：healthz、首页、静态资源、上传 PNG 回读、
  `/api/register` 成功与 422 退化、`/api/samples`。
- 示例 PNG 由脚本实际生成并通过 PNG 头/尺寸校验，两张图均人工目检。

**未完成 / 限制**

- 本沙箱没有 Docker CLI/守护进程且当前用户无 root，因此**未能在此实际执行
  `docker compose build/up`**；Dockerfile/compose 已按标准写法编写并通过 YAML
  解析校验，应用本身在本机用同一 Flask 版本（3.1.x）直接运行完成了全部测试。
  评测环境有 Docker 时应可直接构建启动（镜像仅依赖 Flask，基于 python:3.12-slim）。
- 任务要求的是**仿射**配准；未实现单应性（透视）校正，真实拍摄若有明显透视
  差，三对点的仿射只能近似。
- 未做用户认证/多用户隔离；上传图保存在本地命名卷，适合单机修复工作台。
- EXIF 方向未额外处理（PNG 通常不带 Orientation；按需求始终以原始像素朝向为底图）。
- E2E 中的浏览器库是手动下载到 `/tmp` 的离线自测环境，不属于交付物；
  项目运行本身只需要 `requirements.txt` 中的 Flask。
