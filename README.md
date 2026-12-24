# 中邮网院自学习工具（cpoc_auto）

针对「中邮网院学习客户端」（`C:\Program Files\CPOC\xBrowser.exe`，Qt6/Chromium 内核）的
Windows 自动学习辅助工具。纯 Python 实现，通过 **截屏 + OCR 识别 + 坐标点击** 模拟人工操作，
不修改客户端、不注入进程、不需要客户端插件。

> 当前状态：**初步可用**（2026-12-20 实测：导航、班级/课程完成判定、专区扫描、小节播放、
> 关标签重进专区取最新进度、断点续跑全链路验证通过）。

---

## 一、环境要求

| 项 | 要求 |
|---|---|
| 操作系统 | Windows 10/11（实测 Win11，4K 双屏 7680×2240 虚拟桌面） |
| Python | 3.9+（实测 3.11），安装时勾选 *Add Python to PATH* |
| 权限 | **管理员**（`run.bat` 会自动 UAC 提权，见下） |
| 客户端 | 中邮网院学习客户端已安装并**登录到首页** |
| 网络 | 首次安装依赖需联网（`run.bat` 默认走清华镜像，国内快） |

为什么必须管理员：客户端以管理员身份运行，Windows UIPI 会拦截普通权限进程对它的
输入注入与窗口控制；提权后点击/截屏/最小化才全部有效。

### 依赖包（requirements.txt；run.bat 首跑自动建 .venv 安装）

| 包 | 实测版本（2026-12-22） | 说明 |
|---|---|---|
| rapidocr-onnxruntime | 1.4.4 | 直接依赖（约束 >=1.3.0）：OCR 识别 |
| pycaw | 20260927 | 直接依赖：Windows Core Audio 会话 API（客户端静音） |
| comtypes | 1.5.0 | pycaw 的 COM 基础（传递） |
| psutil | 7.2.2 | 静音会话的进程名匹配（传递+pycaw 依赖） |
| numpy | 2.4.6 | 截屏像素分析/模板匹配（传递） |
| pillow | 13.0.0 | 截图裁切/保存（传递） |
| onnxruntime | 1.32.0 | rapidocr 推理后端（传递） |
| opencv-python / pyclipper / shapely / PyYAML / six | 5.1.0.95 / 1.4.0 / 2.2.0 / 6.0.5 / 1.17.0 | rapidocr 传递依赖 |

- Python 推荐 **3.10–3.12**（实测 3.11.5 + Win11 全功能通过；3.9 为下限但未实测）；
- requirements.txt 只约束 `rapidocr-onnxruntime>=1.3.0` 与 `pycaw`，其余由 pip 自动
  解析；某 Python 版本装不上时优先换 3.11；
- 仅支持 Windows：静音依赖 Core Audio（pycaw）、窗口控制依赖 Win32 API（ctypes 标准库）；
- 手动安装：`python -m venv .venv && .venv\Scripts\pip install -r requirements.txt`
  （国内加 `-i https://pypi.tuna.tsinghua.edu.cn/simple`）。

## 二、快速开始

1. 安装 Python（勾选 Add to PATH）；
2. 启动客户端并登录，停在「中邮网院」首页即可（**不需要**手动进任何页面，工具会自己导航，
   也支持从任意页面断点续跑）；
3. **双击 `run.bat`**（不带参数 = 跑一次自检 `selftest`）。
   首次运行自动创建 `.venv` 并用清华镜像安装依赖（OCR 模型下载约几分钟）；
4. 开始自动学习：

```bat
run.bat run
```

会弹 UAC「是」。随后弹出**普通（非最小化）控制台窗口**显示实时日志——
**运行期间不要动鼠标键盘**（工具要接管输入做悬停/点击），也不要关闭该控制台窗口。

## 三、命令参考

所有命令都经 `run.bat` 启动（自动 UAC 提权；非管理员双击时原窗口会退出、另开提权窗口）。

| 命令 | 作用 |
|---|---|
| `run.bat` / `run.bat selftest` | 自检：管理员权限、窗口查找、截屏亮度/黑遮罩、OCR 抽样。不抢焦点 |
| `run.bat selftest ops` | 能力探测：最小化→恢复链路（含 ShowWindow/PostMessage/任务栏兜底），会短暂操作客户端窗口，结束后恢复原状态 |
| `run.bat run` | **自动学习主流程**（详见第四节） |
| `run.bat run 培训班名` | 同上，但命令行指定的培训班名覆盖 `config.json` 的 `study.target_class` |
| `run.bat shot 标签` | 截一张客户端当前画面存 `shots/标签.png`（会置前最大化） |
| `run.bat ocr` | 对当前截屏整页 OCR，打印全部文本+屏幕坐标（调试选择器） |
| `run.bat probe [x y]` | 可选先点击 (x,y)，再整页 OCR 写 `probe_ocr.txt`（带坐标，调试页面结构） |
| `run.bat zone` | 调试：对当前「网院课程专区」页整页滚动扫描，打印全部进度值、剩余学习按钮与完成判定 |
| `run.bat tabx 标签名` | 调试：标签栏叉号模板匹配（悬停标签后匹配并裁图存盘） |

行为说明：

- `run` 命令带**重启监督环**：python 异常退出后 10 秒自动重启（最多 30 次），
  服务器端学习进度不会丢；但**监督环救不了被关掉的控制台窗口**（窗口关了 bat 也就没了）；
- 其他命令是一次性的，结束打印 `===== done =====` 并暂停等待按键；
- `run` 的日志写入 `logs/run_时间戳.log`；`zone`/`tabx` 写 `logs/zone_*.log`、`logs/tabx_*.log`。

## 四、自动学习流程（run）

1. 导航：首页点「中邮网院」→ 邮储银行分院 → 悬停「个人中心」→「我的培训」→ 点「专业培训」
   （悬停链带重试与移开重悬兜底）；
2. 选培训班：`study.target_class` 非空（或命令行指定）则自动点该班行的「学习」；
   为空时走**文件式交互**（见第六节）；
3. 学习中心（课程列表）逐行判完成并跳过：**「学习是否完成」列含「已完成」**，
   或 **学习时长(分钟) ≥ 课程时长(分钟)**（实测已完成课程两列相等；个别行两列倒挂，
   故只作跳过参考，最终完成以专区扫描为准）；已完成的课程名记入跳过集合防死循环；
4. 对未完成课程点行内「学习」→ 新标签「网院课程专区」→ 整页滚动扫描进度；
   全部小节 ≥99% 且无剩余学习按钮 = 课程完成，关专区回学习中心继续下一门；
5. 专区内循环：点第一个未完成小节的「学习」→「中邮网院课程播放」页 →
   读左下角「学习进度」→ 确认播放后**最小化客户端**，每 `check_interval` 秒恢复检查一次
   （进度连续 `stall_unminimize_after` 次不变则取消最小化保持播放）；
6. 小节播到 100% 后：**点叉号关播放标签 → 连旧专区标签一起关掉 → 回学习中心 →
   重新点该课程行内「学习」进入全新专区标签**取最新进度，再找下一个未完成小节。
   （不用 F5 刷新，原因见第七节「实测结论」）；
7. 本班所有课程完成 → 日志出现「全部流程结束」类收尾并退出；
   `study.auto_next_class=true` 时才会继续找下一个培训班（默认关）。

## 五、配置文件 config.json

| 键 | 说明 | 仓库默认值 |
|---|---|---|
| `window.title_contains` | 客户端窗口标题关键字 | `["学习客户端"]` |
| `window.class_prefix` | 窗口类名前缀（Qt） | `"Qt"` |
| `timing.page_wait` / `hover_wait` / `max_retries` / `retry_wait` | 导航等待/悬停/重试参数 | `2.0 / 0.9 / 3 / 3` |
| `player.minimize_during_study` | 播放时最小化客户端（减少打扰、规避遮罩） | `true` |
| `player.check_interval` | 最小化后检查进度的间隔（秒） | `120` |
| `player.fast_progress_threshold` | 进度达到该值（%）后缩短检查间隔 | `90` |
| `player.fast_check_interval` | 接近完成时的检查间隔（秒，须小于 check_interval） | `30` |
| `player.stall_unminimize_after` | 进度连续 N 次不变则不再最小化 | `3` |
| `player.restore_timeout` | 最小化唤醒后恢复窗口失败的重试总时长（秒）；期间视频照常播 | `180` |
| `player.restore_retry_wait` | 恢复重试间隔（秒） | `10` |
| `study.auto_next_class` | 本班学完后是否自动换下一个培训班 | `false` |
| `study.target_class` | 固定学习的培训班名（空=交互选择） | `"网点运营人员学习专区"` |
| `study.class_name_filter` | 班级名过滤（未用） | `""` |
| `pause_on_error` | 出错暂停等回车；`false`=直接退出（配合监督环自动重启） | `false` |
| `ocr.backend` | `auto` / `rapid` / `win` | `"auto"` |

调试时建议把 `pause_on_error` 改回 `true`（出错停在截图+暂停，方便看现场）。

## 六、培训班交互选择（target_class 为空时）

1. 工具到达培训班列表页后，把本班列表写入项目根目录 `class_list.txt`（每行一个序号+班名）；
2. 你在**同目录**创建/编辑 `select.txt`，内容只写序号数字（如 `5`），保存即生效；
3. 工具轮询读取 `select.txt`（15 分钟超时），消费后自动删除；
4. 注意写文件**不能带 BOM**（PowerShell 用
   `[System.IO.File]::WriteAllText("$PWD\select.txt","5")`，
   不要用 `Set-Content -Encoding UTF8`——它的 BOM 会让数字失效）。

## 七、关键设计决策与实测结论（续作/排障必读）

- **页面判定绝不使用窗口标题**：标题残留过期页面名（如停在专区时标题仍显示播放页），
  只用「标签栏签名 + 页面内容 OCR 签名」双来源判定；
- **外部 F5/Ctrl+R 刷新对该客户端无效**（2026-12-20 实测：3 次按键+点击还焦点、9 次整页
  OCR 采样，重载标记文字一次未消失）——专区旧标签永远不会自动更新进度。因此小节播满后
  采用「关旧标签、重新进专区」方案：新标签页加载必然取到服务器最新数据，顺带避免遗留
  无用标签。`cpoc/bot.py` 里已删除 F5 刷新代码，勿再引入；
- **关标签唯一有效方式是点标签右侧叉号**（模板匹配 `cpoc/assets/tab_x.png` + 点击）；
  中键、右键菜单、Ctrl+W 在该客户端均无效；
- **截屏**：GDI BitBlt 抓窗口区域；客户端有防截屏黑遮罩，检测到全黑自动重试；
  BitBlt 要求客户端在前台，`capture_items()` 每次自动置前（置前失败会走任务栏兜底）；
- **点击坐标**：全部来自实时 OCR 定位的元素中心，经 SendInput 0–65535 归一化绝对坐标
  （含 MOUSEEVENTF_VIRTUALDESK）注入，天然适配任意分辨率/DPI/多屏，无硬编码坐标；
- **OCR**：主后端 RapidOCR（onnxruntime 离线模型，带坐标，4K 整页约 3–6 秒）；
  兜底 Windows 内置 OCR（仅文本无坐标）；
- **完成判定**：课程级=专区整页滚动扫描所有进度值 ≥99% 且无剩余「学习」按钮；
  学习中心时间列仅作跳过参考（存在倒挂行）；
- **课程列表是多页的**（序号跨页连续，如 41+）：分页条必须取自**最新截屏**——
  课程列表渲染完成前的早期截图不含分页条，拿它找「下一页」会把有下一页误判成没有
  （2026-12-21 实测 bug）；点「下一页」后新页表格渲染需约 5-7 秒，要等首行指纹
  变化再扫描，等满窗口仍不变才判末页（末页「下一页」禁用、点击无效）；
- **托管课程静音（系统级按应用）**：机器人启动时静音客户端（xBrowser 进程）的
  音频会话（Windows Core Audio / pycaw，`player.mute_video` 配置）；系统音量、
  其他软件不受影响，学习进度在服务端记账与声音无关；正常退出（含 Ctrl+C）自动
  恢复，被强杀保持静音时用 `python main.py unmute` 恢复。播放页控制条的静音
  按钮方案已调研后放弃：播放中控制条自动隐藏、依赖页面 UI 不稳定（2026-12-22）；
- **每日学习超 4 小时滑块解锁**：新打开播放页时中央弹「请滑动滑块继续学习」弹窗；
  机器人按 OCR 定位双箭头滑块（`>>`），以滑轨提示文字中心推算滑轨右端（≈2×提示x−滑块x+150），
  `win.mouse_drag`（smoothstep 平滑轨迹）按住拖到右端松开，校验弹窗关闭、失败重试 3 次；
  播放循环内也复查弹窗（播放中途跨阈值时会再弹）。调试命令：`python main.py unlock`；
- **播放页右侧当前小节标题是橙色高亮而非蓝色**：像素级「蓝字小节名」检测在播放页
  通常读不到（日志「当前小节: None」属正常）；小节完成记录靠进度值主判定 +
  「进入即 100% 时按所在行标题兜底」二保险，不依赖蓝字检测。

## 八、日志与截图

- `logs/run_YYYYMMDD_HHMMSS.log`：主流程日志，**UTF-8 编码**，
  PowerShell 读取加 `-Encoding UTF8`；行格式 `日期 时间 [级别] 消息`；
- `logs/zone_*.log` / `logs/tabx_*.log`：调试命令输出；
- `shots/NN_标签.png`：关键步骤截图（`01_fail_sig.png` 等 = 页面签名等待超时现场；
  `*error.png` = 出错现场）；
- 排障顺序：先看日志尾部找 `[ERROR]`/`Traceback` → 对照同时间 `shots/` 截图看页面实际状态。

## 九、使用注意与已知限制

1. **运行期间不要动鼠标键盘**：悬停下拉、点击、滚动都靠工具注入输入；
2. **不要关控制台窗口**：关了 bat 与 python 一起停（监督环只重启 python）；
   想停就在控制台按 Ctrl+C 或让它跑完；
3. 你本人操作电脑（切窗口、点任务栏）可能触发前台锁，使当轮置前/恢复失败；
   播放等待期的恢复失败会**自动重试最长 `player.restore_timeout` 秒**（期间视频照常播、
   时长照记），短暂干扰不会中断流程；超过重试时长仍失败才会退出，监督环自动重启续跑，
   **服务器端学习进度不丢**，属可恢复中断；
4. 播放小节期间客户端被最小化是**有意行为**（减少打扰+规避遮罩），视频照常播、时长照记；
5. 客户端改版（菜单/按钮文字变化）需要同步改 `cpoc/bot.py` 顶部的 `TAB_*` 常量与页面签名；
6. 「已完成小节名」兜底跳过依赖播放页蓝字小节名，与专区行标题不保证一致；
   主判定始终靠专区进度值，名称匹配只是 OCR 漏读时的二保险；
7. 不要同时开多个 `run` 实例（会互相抢客户端焦点）；
8. `done_courses.json` 按「培训班+课程名」缓存专区整页扫描实测全 100% 的课程
   （学习中心列状态与服务器进度不一致时免去每次点进专区复核的数分钟开销）；
   需要强制全部课程重新验证时删除该文件即可。

## 十、故障排查速查

| 现象 | 处理 |
|---|---|
| `找不到中邮网院客户端窗口` | 客户端没开或没登录；先启动并停在首页 |
| 日志 WARN `当前进程非管理员权限` | 没用 run.bat 启动；UIPI 会拦截输入，必须提权 |
| UAC 点了「否」 | 运行不会开始；重新 `run.bat run` 并点「是」 |
| `等待页面签名 ... 超时` + 截图 | 看同时间 shots 截图：页面没到位/被遮挡/登录态失效；必要时手动把客户端摆到首页再重启 run |
| `客户端无法置前` | 有窗口盖住客户端或前台锁；把客户端手动置前后重启 run（或等下轮监督环重启自愈） |
| 播放进度长时间不变 | 看 `stall_unminimize_after` 是否触发取消最小化；仍不变则视频可能需手动干预一次 |
|  pip 安装慢/失败 | run.bat 已内置清华镜像+默认源双兜底；也可手动 `.venv\Scripts\pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt` |
| 日志中文乱码 | 用支持 UTF-8 的查看方式（PowerShell `-Encoding UTF8`），控制台默认 GBK 属正常 |

## 十一、文件结构

```
cpoc_auto/
├─ run.bat              # 启动器：UAC 自提权 + venv 引导 + run 监督环（保持纯 ASCII+CRLF）
├─ main.py              # 入口与命令分发（selftest/shot/ocr/probe/zone/tabx/run）
├─ config.json          # 配置（见第五节）
├─ done_courses.json    # 已完成课程持久缓存（运行时生成，不入库）
├─ requirements.txt     # 依赖（rapidocr-onnxruntime 等）
├─ cpoc/
│  ├─ bot.py            # 学习状态机（导航/判定/播放循环/关标签重进）
│  ├─ win.py            # 纯 ctypes 窗口/截屏/输入封装（SendInput 归一化坐标等）
│  ├─ vision.py         # RapidOCR 封装：find_text/分组/表格列解析/蓝字检测
│  ├─ winocr.py         # Windows 内置 OCR 兜底（仅文本）
│  ├─ logutil.py        # UTF-8 日志
│  └─ assets/tab_x.png  # 标签叉号模板
├─ probe.py             # 独立探测脚本（置前+截屏+OCR→probe_ocr.txt）
├─ logs/  shots/        # 运行日志与截图（不入库）
└─ .venv/               # 虚拟环境（不入库）
```

## 十二、更新与反馈

- 仓库：`git@github.com:syrangl/cpoc-auto-study.git`（main 分支）；
- 更新：`git pull` 后重新 `run.bat run` 即可（依赖无变化时不用重装）；
  **注意 run.bat 只在 .venv 不存在时安装依赖**：若 pull 后 requirements.txt 有新增
  （如 2026-12-22 新增 pycaw），需手动执行
  `.venv\Scripts\pip install -r requirements.txt` 补装；
- 排障求助时请附：`logs/run_*.log` 尾部 + 同时间 `shots/` 截图。