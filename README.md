# NewsHOT — 每日热点新闻获取系统 MVP

> 由工作区 `daily-news-brief` 迁移并改名，可在任意目录运行，无路径依赖。

基于 `Alionkissadeer/ai-daily-news` 改造的本地中文版：采集 17 家媒体 → 24 小时窗口过滤 → 去重打分 → 分类屏蔽娱乐 → 国内 10 条 + 国际 10 条 → 中文化 → 天气 → 三段式播客脚本 →（可选）MP3。默认不依赖大模型 Key，也不依赖 GPU。

## 1. 运行

### 图形界面（推荐）

```bash
pip install -r requirements.txt
python run_app.py            # 自动打开 http://127.0.0.1:8765
```

Windows 直接双击 `run_app.bat`。界面提供：17 家信源勾选、运行参数保存、立即生成（演示/真实）、实时日志轮询、浏览器内新闻速览与音频播放器、运行历史、脚本在线查看与 MP3 下载、每日定时与生成后自动播放开关。服务只监听本机回环地址。

界面参考 AIHOT 的信息产品语言：左侧导航外壳、暖白纸底、青绿主交互色与朱红 HOT 标记、well 凹槽日志区与 pill 控件；默认跟随系统深浅主题，侧栏可手动切换并记住选择。

参考 AIHOT 的「前端 + API + 运行面板」交互模型，但不引入 PostgreSQL / pg-boss / 三进程架构：NewsHOT 用 FastAPI 单进程 + SQLite 记录运行历史，降低部署与维护成本。

### 命令行

```bash
python run_daily.py --demo                 # 内置样例，离线验证全流程
python run_daily.py --hours 24 --top 12    # 真实采集
python run_daily.py --city 北京 --audio    # 固定城市并生成 MP3
python -m unittest discover -s tests -v    # 72 项确定性测试
```

Windows 也可用 `run_daily.bat`，它只是把参数转给 `run_daily.py`。**注意区分**：`run_app.bat` 打开的是带界面的软件，`run_daily.bat` 是一次性命令行任务——双击后跑完生成即停住显示结果，不会打开界面；日常使用软件请双击 `run_app.bat`。该 bat 与 `run_app.bat` 一样会自动探测带依赖的 Python（内置版 → 系统 python → py -3），不再受 Windows 商店占位符影响，失败时会暂停显示错误而非闪退。界面演示运行时填「输出标记」如 `demo`，结果写成 `script-YYYY-MM-DD-demo.md`，不会覆盖正式稿。

生成文件统一另存到项目根目录的 `output/`：`raw-YYYY-MM-DD.json`（原始条目）、`health-YYYY-MM-DD.json`（信源健康检查）、`selected-YYYY-MM-DD.json`（入选条目）、`script-YYYY-MM-DD.md`（播客脚本）、`podcast-YYYY-MM-DD.mp3`（开启音频时）。`data/` 只保留翻译缓存与 SQLite 运行记录。

## 2. 配置

### 信源勾选与兜底（`config/feeds.yaml`）

17 家媒体各有一个 `enabled` 开关，即“勾选”状态；`channels` 标注优先订阅的国际 / 时政 / 财经 / 科技频道；`urls` 是官方 RSS 候选，`fallback` 是 Google News 站内订阅。Reuters、AP、CNN 官方 RSS 已失效，只走兜底。

采集规则：**没有发布时间的条目直接丢弃**，发布时间在未来或早于 `--hours` 窗口的条目也丢弃。这样旧 feed 不会冒充“最近 24 小时”。

### 运行参数（`config/settings.yaml`）

| 参数 | 含义 | 默认 |
|---|---|---|
| `lookback_hours` | 采集时间窗 | 24 |
| `top_n` | 入选总条数 | 20 |
| `domestic_count / international_count` | 国内 / 国际固定条数，国内先播 | 10 / 10 |
| `max_per_source` | 单一媒体最多入选数，防止被一家刷屏 | 6 |
| `article_fetch.enabled` | 标题过短时抓取原文 description 补全摘要 | true |
| `classifier.block_entertainment` | 屏蔽娱乐圈新闻 | true |
| `classifier.llm.enabled` | 启用 LLM 分类接口 | false |
| `translator.enabled` | 英文标题与摘要中文化 | true |
| `translator.provider` | `mymemory`（免费接口）或 `ollama`（本地 9B 模型） | mymemory |
| `weather.mode` | `auto`（IP 定位）或 `fixed` | auto |
| `weather.provider` | `open-meteo` 或 `openweathermap` | open-meteo |
| `podcast.min_chars / max_chars` | 中文字符数区间；只做非空/超长校验，不靠解说凑时长 | 200 / 4000 |
| `audio.enabled` | 运行参数中的默认音频开关；命令行未传 `--audio` 时沿用 | true |
| `audio.auto_play` | 生成完成后用本机默认播放器自动播放（手动与定时都生效） | true |

「立即生成」区的「生成 MP3 音频」是**本次运行**的临时开关：不勾选时，即使运行参数里 `audio.enabled` 为 true，也不会合成音频、更不会自动播放；勾选则本次合成。命令行 `run_daily.py --audio` 同理，未传时沿用运行参数配置。

天气源顺序：OpenWeatherMap（仅在配置 Key 且 provider 指定时）→ Open-Meteo → wttr.in。全部失败时输出“天气数据暂不可用”，**不编造温度**。IP 定位使用 `lang=zh-CN`，返回「昆明」而不是 `Kunming`；固定城市也可直接写中文。

### 中文化

英文源的标题与摘要默认译成简体中文后进入脚本，原文保存在 `title_original` / `summary_original`（字段名为英文键）供核对。翻译链路：免费接口 → 本地 Ollama 9B 模型 → 保留原文；结果写入 `data/translation-cache.json`，重复运行不重复消耗配额。媒体名如 `France 24`（法国24台）也在同一层转换，另做人名音译与图标、英文括注清理。用 `python run_daily.py --no-translate` 可保留原文。开场按原始需求保留 `Hello`（英文单词）一词，其余播报内容为中文。

### 主权地区表述

台湾、香港、澳门一律带明确中国归属，规则集中在 `src/processor/sovereignty.py`，覆盖简体、繁体（`台灣`、`澳門`）与英文（`Taiwan`、`Hong Kong`、`Macao`）写法，对已合规表述幂等，不会叠成「中国中国台湾」：

- 文档（Markdown 脚本、JSON 归档、浏览器新闻速览）：写作 **台湾（中国）/ 香港（中国）/ 澳门（中国）**；
- 语音口播：读作 **中国台湾 / 中国香港 / 中国澳门**；
- 链接 URL 保持原样，避免点击失效。

历史输出已于 2026-12-03 一次性回溯规范化，原文件备份在 `.workbuddy/backup-sovereignty/`。

### LLM 分类接口

`src/processor/classifier.py` 定义了 `LLMClassifier`，兼容 OpenAI `/chat/completions`。在 `settings.yaml` 填 `classifier.llm.base_url`、`model`，并把 Key 写入环境变量 `LLM_API_KEY`（可放 `.env`），运行时加 `--llm`。未配置时走关键词规则分类，接口不变，后续换模型不影响调用方。

### 语音

默认 Edge TTS，零 GPU，无需 Key。`edge_voice_a`（男声，默认 `zh-CN-YunyangNeural`，专业沉稳，News 播报类别，语速 -3%、音调原值、音量 +15%）播报开场、新闻标题与结束语；`edge_voice_b`（女声，默认 `zh-CN-XiaoxiaoNeural`，语速 -5%、音调 -8Hz、音量原值）播报新闻摘要与天气。

**英文发音**：播报文本中的英文片段（如 `Hello`、`Nvidia`、`CPC`、`Apple Watch`）会自动切出，交给英文母语音色朗读，避免中文音色念英文带中文腔；中文片段仍用上面的男女声。英文音色可用 `edge_voice_en_a`（男，默认 `en-US-GuyNeural`）与 `edge_voice_en_b`（女，默认 `en-US-JennyNeural`）覆盖。脚本文本不变，链接仍只留在 Markdown 文件里，不进入语音。

**播音腔取向**：Edge TTS 的大陆女声中，只有 `XiaoxiaoNeural` 标注了 News（新闻播报）类别；
`XiaoyiNeural` 属 Cartoon/Novel，是「甜」的来源，故换回前者。听感以央视新闻主播（如李梓萌）的中低音、克制、字正腔圆为目标，靠 ffmpeg 后处理链实现，而非依赖音色本身：

- `acompressor` 压缩动态，让每个字都饱满持续，不忽大忽小；
- 200Hz 提升胸腔厚度；3.2kHz 由提升改为 **-4dB 衰减**（该频段正是甜脆/发嗲峰值）；6kHz 以上高频搁架 -3dB 压暗齿音；
- `loudnorm` 归一化到 -16 LUFS，响度适中不刺耳。

此前在 3.2kHz 做 +2dB 提升恰是在放大甜感，已纠正；Edge TTS 免费服务不支持 Azure 的 `newscaster` 风格标签（实测返回无音频），故走后处理路径。后处理失败时自动降级为原始合并音频，不会丢播客。非大陆音色（如中国台湾地区音色）有口音，不用作普通话播报。脚本按角色切分后分别合成再合并，`男声：` / `女声：` 标签不会被念出。合并依赖 `imageio-ffmpeg` 自带二进制或系统 `ffmpeg`。可选本地 Index_TTS：把 `audio.engine` 改为 `indextts`，并设置 `INDEXTTS_PYTHON`、`INDEXTTS_CWD`、`INDEXTTS_VOICE`（参考音频路径）；该引擎只有单一音色，但同样不会读出角色标签。

## 3. 定时播报

界面「运行参数」里勾选「启用每日定时」并填写「定时时刻」，保存后由软件内置调度器在本地时间到点时开始生成。**注意：定时时刻是「开始生成」的时间，不是「开始播放」的时间。** 播客会在采集、去重、翻译、天气、脚本、语音合成六步全部完成后自动播放，通常约 3 分钟后播放（信源失败多时更久）；开场白中的“现在时间”自动显示定时时刻加 3 分钟。若同时勾选「默认生成音频」和「生成后自动播放」，生成成功后用系统默认播放器播放；关闭软件则不触发。调度去重键为「日期@时刻」并写入 SQLite：同一天同一时刻只触发一次，重启不会重复；**若当天已跑过、之后把时刻改到更晚，到新时刻会再触发一次**（改到更早的时刻不在当天补跑）。界面设置区与运行日志会实时显示进度与播放结果。

也可改用 Windows 任务计划程序创建每日任务：

- 程序：项目根目录下的 `run_daily.bat`（填绝对路径）
- 参数：`--hours 24 --audio`（默认 20 条：国内 10 + 国际 10）
- 起始目录：项目根目录
- 触发器：每天 07:00

开场白里的“现在时间”自动取“定时时刻 + 3 分钟”，无单独配置项。

### 开机自启动（Windows）

界面「运行参数」里勾选「开机自启动」，勾选后立即生效，无需点「保存参数」。开启后会在当前用户的注册表启动项（`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`）写入一条 `NewsHOT` 记录，登录 Windows 后用 `pythonw.exe` 静默启动 `run_app.py --service`：

- 不弹浏览器、不显示控制台窗口；
- 软件在后台持续运行，到点由内置调度器自动生成并播放播客；
- 运行日志写入 `data/autostart.log`，需要界面时手动打开 `http://127.0.0.1:8765/`；
- 已在运行时重复启动不会占用端口，会直接退出；
- 取消勾选即删除该启动项，不影响当前正在运行的软件。

该功能仅 Windows 可用；非 Windows 环境下开关自动置灰。它不需要管理员权限，也不会修改系统级启动项。

## 4. 三段式脚本结构

1. 开场：`Hello，大家好！今天是 XXXX 年 XX 月 XX 日，星期 X，现在时间：hh:mm。欢迎收听每日热点新闻。`
2. 中段：先 `## 国内新闻` 10 条，再 `## 国际新闻` 10 条；男声播标题，女声播摘要。脚本里的标题是可点击 Markdown 链接，语音层剥离链接与分组标题，不播报新闻来源。摘要为空、与标题重复或只是记者现场连线时不播第二遍，也不追加任何评价、预测或补充解说。
3. 收尾：女声播 `今天，<城市><天气>……`，男声播 `感谢各位的收听，我们明天见！`

长度控制只收紧过长摘要，不追加内容凑字数；实际时长取决于当日新闻量与摘要长度。`validate_script` 同时校验必需语句、字数区间与旧角色标签是否已清除。

## 5. 已验证结果与当前限制

- 72 项单元测试通过（流水线 + Web 层）；演示数据固定产出国内 10 + 国际 10。真实采集按国内优先排序；若当日国内信源可用条目不足 10 条，会用国际条目补足 20 条（本次真实运行为国内 1 / 国际 19）。最新脚本含 20 个可点击链接，无 `主播甲/乙`、无解说套话、无现场连线碎片、无来源播报；全文仅保留需求指定的开场 `Hello`（英文单词）。
- 「州长：…库尔斯克州…」会补成「库尔斯克州州长：…」；只有标题的条目会尝试抓取原文 description，仍无摘要时保留链接供查看，不编造内容。
- 自动 IP 定位得到「昆明」并成功取到当日天气；风况按蒲福风级只播中文描述，例如「软风」；Edge TTS 已按男声/女声分轨合成并合并为 MP3，空音频会有限重试。
- 本机环境下 `news.google.com` 代理多次返回 502，导致依赖兜底的媒体采集失败；能直连的官方源当前为塔斯社、France 24、CGTN。`data/health-*.json` 记录每家信源的具体错误，便于换网络后复核。
- Web 层只监听 `127.0.0.1`，写操作要求页面下发的令牌；运行任务单并发，文件下载按白名单校验文件名，防止路径穿越。
- 翻译链路已可用；免费接口按 IP 有每日配额，超出后自动切本地模型，本地 9B 单次翻译约 30 秒，速度低于免费接口。

## 6. 代码结构

```
config/feeds.yaml           17 家信源、勾选开关、兜底订阅
config/settings.yaml        运行参数
src/config.py               YAML 配置加载
src/collectors/rss.py       RSS 采集、24h 窗口与发布时间校验
src/processor/classifier.py 关键词 / LLM 可插拔分类、娱乐屏蔽
src/processor/preprocessor.py 三层去重、时间衰减评分、多样性上限、Top N
src/processor/translator.py  英文中文化、媒体名转换、人名音译、翻译缓存
src/weather/weather.py      IP 定位、三路天气源、中文天气播报
src/podcast/script.py       三段式脚本与长度校验
src/audio/tts.py            Edge TTS / Index_TTS 入口（成熟男女声）
src/audio/player.py         生成后调用系统默认播放器
src/handler.py              六步主流水线
output/                     脚本、MP3、入选 JSON 与健康检查
src/web/app.py              FastAPI 单端口：页面、配置、运行、新闻预览与文件下载
src/web/service.py          配置白名单写入、原子落盘
src/web/store.py            SQLite 运行历史与调度状态
src/web/runner.py           单并发执行、日志落库、每日定时
web/                        原生前端界面（信源、参数、日志、新闻速览、播放器、历史）
run_app.py / .bat           图形界面启动入口
run_daily.py / .bat         CLI 与 Windows 定时入口
tests/test_pipeline.py      流水线确定性单元测试
tests/test_web.py           Web 层确定性单元测试
```

## 7. 代码审查与优化记录

审查范围：全量源码、依赖、Docker 与 GitHub Actions。上游仓库 `Alionkissadeer/ai-daily-news` 最后推送 2026-05-05，GitHub 安全公告为空。

**已修复的安全隐患**
- 移除未使用的 X/Twitter 采集器：原代码读取 `auth_token` / `ct0` 浏览器 Cookie 模拟登录，凭据泄露与条款风险；项目无此需求。
- 移除未使用的 Telegram / 微信公众号 / Server酱发布器：原代码把凭据拼进请求 URL、支持由环境变量指定任意 API 基址，存在凭据外泄与服务端的请求伪造面；项目仅输出本地文件。
- 移除遗留的 Podcastfy 语音模块：原代码把 LLM Key 写入进程环境变量并依赖未声明的依赖。
- 本地语音调用改为参数经命令行参数传入，不再把外部文本拼进被执行的 Python 源码。
- RSS 文本去掉 `<script>` / `<style>` 内容；非 `http(s)` 链接直接丢弃。
- GitHub Actions 与 Dockerfile 原本调用不存在的 `python src/handler.py 24`，且注入十余项与本项目无关的密钥；已改为 `run_daily.py` 且只保留必要的 LLM Key。

**已修复的性能问题**
- 条目中文化由串行改为最多 4 路并发，磁盘缓存由每条一次写盘改为整批一次写盘。
- 去重相似度加入长度差粗筛，长度差超过 40% 时跳过序列比对。
- 天气主源超时收敛到 8 秒，超时后尽快切备用源。
- 清理未使用模块后依赖面缩小，安装与导入更快。

**验证**：72 项单元测试覆盖清洗、链接校验、相似度粗筛、参数化调用、输出目录、自动播放与 Web 层配置/新闻预览/API/调度。

底座遵循 MIT 许可，见 `LICENSE`。
