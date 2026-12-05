# thesis-watcher · 投资论点监控系统

一个 7×24 小时运行的服务,持续监控你持仓公司的新闻、SEC 备案、财报、指引和行业动态。

**它不是新闻推送机器人,也不是交易机器人。** 对每一条抓到的信息,它只回答一个问题:

> 这条消息,是否**实质性地削弱、推翻或强化**了我当初买入这只股票的理由?

绝大多数新闻都不是。那些会被记录下来但**永远不会打扰你**。极少数是的,会立刻推送给你,并附上证据、具体动摇了哪条假设,以及一个判断:这是**临时问题**还是**结构性损伤**。

---

## 目录

- [一、部署参考](#一部署参考)
- [二、日常使用](#二日常使用)
- [三、常见操作](#三常见操作)
- [四、更新流程](#四更新流程)
- [五、故障排查](#五故障排查)
- [六、它是怎么判断的](#六它是怎么判断的)
- [七、从零重建](#七从零重建)
- [八、安全须知](#八安全须知)
- [九、文件地图](#九文件地图)

---

## 一、部署参考

| 项目 | 示例配置 |
|---|---|
| **服务器** | Ubuntu 22.04 / 24.04 VPS（如 AWS EC2 t3.micro，1 vCPU / 1 GB RAM 即可） |
| **项目路径** | `~/thesis-watcher` |
| **部署方式** | 原生（systemd + venv）或 Docker Compose |
| **服务名** | `thesis-watcher` |
| **Python** | 3.10 – 3.12 |
| **仓库** | `github.com/viking-114/stock-thesis-watcher` |
| **语义分析模型** | 任意 OpenAI 兼容接口模型（支持 OpenAI、xAI Grok API 等） |
| **输出语言** | 简体中文 / English / 繁體中文 / 日本語 |
| **日报时间** | 每天 08:00 (`Asia/Shanghai`) |
| **自动备份** | 每晚 03:00 |
| **健康探测** | 每 10 分钟 |
| **实际内存占用** | 约 70–90 MB |

**示例监控组合**（全部通过 `config/thesis.yaml` 配置，可随时增删）

`PG` `PM` `NVDA` `AVGO` `ANET` `MRVL` `VRT` `CEG` `FCX` `CRWD` `LLY` `RKLB`

**四条最常用的命令**

```bash
sudo systemctl status thesis-watcher      # 看状态
journalctl -u thesis-watcher -f           # 看实时日志(Ctrl+C 退出,不会停服务)
sudo systemctl restart thesis-watcher     # 重启
./scripts/healthcheck.sh                  # 完整体检
```

---

## 二、日常使用

### 2.1 什么时候会主动推送给你

**只有这四种情况**,其余时间它保持安静:

| 情况 | 时机 | 频率 |
|---|---|---|
| **严重(CRITICAL)** | 立即 | 罕见。必须满足证据规则 A/B/C 之一 |
| **重大利好** | 立即 | 罕见。严重度和置信度都要 ≥80 |
| **每日摘要** | 每天 08:00 | 固定,每天一条 |
| **系统健康告警** | 45 分钟没成功扫描 | 正常不会有 |

**观察级(WATCH)不会立即推送**,攒到第二天早上的日报里。
**普通新闻(INFO)永远不推送**,只进数据库存档。

实测量级:每天抓约 150–180 篇文章,其中大部分判为 INFO,几条 WATCH/POSITIVE 进日报,**即时告警通常是 0**。

所以你的日常体验应该是:**每天早上一条日报,其余时间安静。**

> 如果哪天早上没等到日报,或者收到「监控系统健康告警」—— 那本身就是个信号,说明系统出问题了。

### 2.2 Telegram 命令

直接给 `@your_thesis_watcher_bot` 发这些:

| 命令 | 作用 |
|---|---|
| `/status` | 系统状态:运行时长、上次扫描、数据源健康、24 小时事件数 |
| `/scores` | 示例持仓的当前论点评分 |
| `/portfolio` | 监控清单和每只票的持仓角色 |
| `/watch` | 最近 7 天的观察级事件 |
| `/critical` | 最近 30 天的严重级事件 |
| `/ticker NVDA` | 单只标的:论点全文、当前评分、评分变动历史、近期事件 |
| `/health` | 每个数据源的健康状况、失败原因、近期错误 |

**这些命令全是只读的。** 系统没有任何券商连接,也没有任何下单代码 —— 想让它交易在技术上都做不到。

### 2.3 告警怎么读

收到严重级告警时,重点看三行:

```
🚨 投资论点告警

标的: NVDA
级别: 严重 (CRITICAL)
置信度: 91/100
论点评分: 88 → 76 ▼

事件:
微软在财报电话会上确认,将下调下一财年 AI 基础设施的计划资本开支。

受影响的论点:                    ← ② 具体动摇了哪条假设
超大规模云厂商的 AI 资本开支持续同比增长。

为何重要:
这直接触及论点的核心机制。若其他超大规模厂商跟进,说明 AI 基础设施
需求可能出现结构性放缓,而非单季度的节奏调整。

判断:                            ← ① 最重要的一行
可能属于结构性问题。
规则 A:已获一手来源证实(SEC 8-K) —— 属于重大披露表格。

信息来源:                        ← ③ 点进去读原文
  1. SEC EDGAR (MSFT) [T1]
  2. Reuters [T2]

建议动作: 需要复核持仓

仅用于投资论点监控,不构成任何交易指令。
```

**① 判断** —— 写的是「可能属于结构性问题」还是「看起来是临时性或周期性的」。这是最重要的一行:临时问题和结构性损伤是完全不同的两回事。下面那行说明它是靠哪条证据规则通过的。

**② 受影响的论点** —— 具体是你 `thesis.yaml` 里的哪条关键假设被动摇了。

**③ 信息来源** —— `[T1]` 是一级源(SEC、公司官方、监管机构),`[T2]` 是路透/彭博这类。**点进去读原文。** 这个系统的作用是让你去读一手资料,不是替你下结论。

### 2.4 评分怎么理解

| 区间 | 含义 |
|---|---|
| 80–100 | 论点稳固 |
| 70–79 | 常规监控 |
| 55–69 | 需要观察 |
| 40–54 | 需要认真复核 |
| 0–39 | 论点可能已失效 |

**股价波动永远不是输入。** 评分只在有实质证据时变动,而且有硬上限:

- 单个事件最多动 **12 分**
- 一天最多跌 **20 分**、涨 **12 分**
- 观察级(WATCH)最多动 **4 分**
- INFO **永远不动分**

所以一条新闻被十家媒体转载,不会让评分崩掉。

每次变动都记录了**时间、原分、新分、原因、来源**,用 `/ticker NVDA` 可以看到完整轨迹。

---

## 三、常见操作

### 3.1 加一只股票

**全部在本地做,改完 push,服务器自动更新。**

1. 编辑 `config/thesis.yaml`,复制一个最像的现有区块,逐字段重写。

关键的四个字段:

```yaml
  - ticker: XYZ
    company_name: "XYZ Corporation"
    cik: "0001234567"              # 可省略,系统会自己从 SEC 映射表查
    portfolio_role: "为什么持有这只票"
    investment_thesis: >
      买入理由的完整叙述。这段文字是 LLM 拿去和新闻比对的基准。

    critical_assumptions:          # ★ 最重要:可证伪的陈述
      - "必须成立的条件一"
      - "必须成立的条件二"

    thesis_breaking_conditions:    # ★ 结构性失败 → 严重级候选
      - "发生这个就说明论点错了"

    warning_signals:               # 早期恶化迹象 → 通常判为观察级
      - "..."
    positive_signals:              # 强化论点的证据
      - "..."

    keywords:                      # ★ 决定文章归属哪只票
      strong: ["XYZ Corporation"]  # 单独出现即可认定
      weak: ["产品名", "CEO名"]     # 需要两个以上才算数
      exclude: ["同名的别家公司"]    # 一票否决

    thesis_score_initial: 70
```

2. 本地验证:

```bash
python -m app.main --check-config
```

3. 测试归属对不对(**这步最容易出问题**):

```bash
python -m app.main --once
```

```bash
sqlite3 data/thesis_watcher.db "select tickers, count(*) from source_articles group by 1;"
```

4. 推送:

```bash
git add -A && git commit -m "加入 XYZ" && git push
```

几分钟后服务器自动更新完毕。**初始评分行会自动创建,不需要任何额外操作。**

**关键词配错的两种表现:**

- **抓不到** → `strong` 写得太窄。加上公司全称、常用简称。
- **误抓** → 某个 `weak` 词太泛。把它移出去,或者加 `exclude`。

> 真实例子:我给 IONQ 配了 `quantum computing` 做弱关键词,结果 IBM 和 Google 的量子新闻全部命中了。那是行业术语,不是 IonQ 的身份标识,后来移除了。同理 `bluebird bio` 被加进 ASTS 的 `exclude`,`Tempus Ex` 和 `transmission electron microscopy` 被加进 TEM 的 `exclude`。

### 3.2 删一只股票

从 `config/thesis.yaml` 里删掉整个区块,push 即可。

**历史数据不会被删除** —— 已有的事件和评分记录还在数据库里,只是不再更新。

### 3.3 修改投资论点

直接编辑 `config/thesis.yaml` 里对应的字段,push。

**最值得反复打磨的是 `critical_assumptions` 和 `thesis_breaking_conditions`** —— 系统就是拿这两组文字去判断新闻材不材料的。写得越具体、越可证伪,判断越准。

写得好的例子:

```yaml
- "一家或多家超大规模云厂商明确且实质性地削减 AI 基础设施支出计划"
```

写得差的例子:

```yaml
- "AI 需求变差"     # 太模糊,什么新闻都能算,也什么都不能算
```

### 3.4 调整灵敏度

编辑 `config/config.yaml`:

| 想改什么 | 改哪里 |
|---|---|
| 告警太多 | `alerts.critical_min_confidence`、`critical_min_severity` 调高 |
| 同一只票反复告警 | `alerts.per_ticker_cooldown_minutes` 拉长(默认 45 分钟) |
| 严重级的证据门槛 | `alerts.independent_tier2_sources_required`(默认 2 家独立二级源) |
| 评分动得太快 | `scoring.max_change_per_event`、`max_daily_decrease` |
| 某家媒体你更信/更不信 | `sources.domains` 里改它的 tier(1 最高,4 最低) |
| 日报时间 | `scheduling.daily_summary_time` |
| 扫描频率 | `scheduling.*_interval_minutes` |
| 日报底部的指令说明 | `telegram.help_footer_in_summary: false` 可关掉 |
| 输出语言 | `app.language`(`zh-CN` / `en` / `zh-TW` / `ja`) |
| 数据保留期 | `database.retention_days`(当前 90 天) |

**有一个开关不要碰:**

```yaml
alerts:
  enforce_critical_evidence: true    # ← 保持 true
```

设成 `false` 会关掉证据门槛,那样它就退化成普通新闻机器人了。

### 3.5 看日志

```bash
journalctl -u thesis-watcher -f
```

只看错误:

```bash
journalctl -u thesis-watcher -p err -S today
```

看最近 200 行:

```bash
journalctl -u thesis-watcher -n 200 --no-pager
```

应用自己还写了一份结构化 JSON 日志(有轮转上限,不会撑爆磁盘):

```bash
tail -f ~/thesis-watcher/logs/thesis_watcher.log
```

### 3.6 手动操作

```bash
cd ~/thesis-watcher
```

立刻发一份日报(不等到早上 8 点):

```bash
./.venv/bin/python -m app.main --summary
```

跑一轮扫描并退出:

```bash
sudo systemctl stop thesis-watcher && ./.venv/bin/python -m app.main --once && sudo systemctl start thesis-watcher
```

⚠️ **服务在跑的时候不要同时跑 `--once`** —— SQLite 只支持单写入者,会报 database is locked。所以上面那条命令先停后启。

验证配置:

```bash
./.venv/bin/python -m app.main --check-config
```

发一条 Telegram 测试消息:

```bash
./.venv/bin/python -m app.main --test-telegram
```

### 3.7 直接查数据库

```bash
cd ~/thesis-watcher
```

最近的非普通事件:

```bash
sqlite3 data/thesis_watcher.db "select ticker, classification, severity_score, substr(event_summary,1,60) from thesis_events where classification!='INFO' order by created_at desc limit 20;"
```

哪些源在正常工作:

```bash
sqlite3 data/thesis_watcher.db "select name, status, total_items, consecutive_failures from source_status order by total_items desc;"
```

被降级的严重事件和降级原因:

```bash
sqlite3 data/thesis_watcher.db "select ticker, raw_classification, classification, evidence_note from thesis_events where downgraded=1 order by created_at desc limit 10;"
```

某只票的评分轨迹:

```bash
sqlite3 data/thesis_watcher.db "select timestamp, old_score, new_score, substr(reason,1,50) from thesis_score_history where ticker='NVDA' order by timestamp desc;"
```

### 3.8 备份与恢复

自动备份已经配好(每晚 03:00,保留 30 份)。手动备份:

```bash
cd ~/thesis-watcher && ./scripts/backup.sh
```

备份内容:数据库 + `thesis.yaml` + `config.yaml`。**`.env` 故意不备份** —— 备份文件会被到处复制,密钥不该跟着跑。

恢复:

```bash
cd ~/thesis-watcher && sudo systemctl stop thesis-watcher
```

```bash
tar -xzf backups/thesis-watcher-YYYYmmdd-HHMMSS.tar.gz && cp thesis-watcher-*/thesis_watcher.db data/ && cp thesis-watcher-*/config/*.yaml config/
```

```bash
sudo systemctl start thesis-watcher
```

---

## 四、更新流程

**你只需要 push,剩下的自动完成。**

```bash
git add -A && git commit -m "改了什么" && git push
```

推送后 GitHub Actions 会依次做:

1. **测试** —— 在 Python 3.10 / 3.11 / 3.12 三个版本上跑 229 个测试
2. **构建镜像** —— 验证 Docker 路径也没坏(虽然我们用的是原生模式)
3. **部署** —— SSH 到服务器执行 `deploy.sh`,然后验证服务健康

服务器上的 `deploy.sh` 会:**先备份数据库 → 拉代码 → 同步依赖 → 校验配置 → 才重启服务**。

**任何一步失败,都完全不碰正在运行的服务。** 所以推错代码最坏的结果是 GitHub 上一个红叉,监控不会停。

不想推代码也能重新部署:GitHub 仓库 → **Actions** → *CI / Deploy* → **Run workflow**。

在服务器上手动更新:

```bash
cd ~/thesis-watcher && ./scripts/deploy.sh
```

---

## 五、故障排查

### 5.1 症状 → 处理

| 症状 | 原因和处理 |
|---|---|
| **完全收不到 Telegram 消息** | `--check-config` 看是不是 `Telegram enabled: False`,说明 token 或 chat id 不对 |
| **日志里出现 `Forbidden`** | chat id 错了,或者你把机器人拉黑/删除了对话。重新给机器人发条消息 |
| **命令没反应** | 你是不是从别的 Telegram 账号发的?只有 `TELEGRAM_CHAT_ID` 那个账号有权限 |
| **某个源显示 degraded** | **正常现象。** 媒体会封爬虫、改 URL。`/health` 看具体原因,其他源照常工作 |
| **SEC 报 403** | `.env` 里 `CONTACT_EMAIL` 没填。SEC 要求自动化客户端表明身份 |
| **一整天全是 INFO** | 多数日子就该这样。确认有在抓:`select count(*) from source_articles` |
| **所有事件的 analyzer 都是 heuristic** | `OPENAI_API_KEY` 没生效。内置分析器是刻意保守的 |
| **告警太多** | 调高 `alerts.critical_min_confidence` / `critical_min_severity` |
| **服务反复重启** | `journalctl -u thesis-watcher -n 100`。九成是 YAML 写错了,`--check-config` 会指出具体字段 |
| **database is locked** | 服务在跑的时候又手动跑了 `--once`。停掉一个 |
| **日报时间不对** | `.env` 的 `APP_TIMEZONE` 和 `config.yaml` 的 `app.timezone` 要一致 |
| **磁盘满了** | 见下面 5.2 |

### 5.2 磁盘空间(这台机器的老问题)

这台 EC2 只有 6.8G 盘,历史上被 systemd 日志吃掉过 656MB。已经做了两处永久修复:

- `journald` 上限锁在 200MB(`/etc/systemd/journald.conf.d/99-size.conf`)
- `rsyslog` 已关闭(和 journald 完全重复,白占一份空间)

如果哪天又紧张了:

```bash
df -h / && sudo du -xh --max-depth=1 /var 2>/dev/null | sort -rh | head -8
```

安全的清理:

```bash
sudo apt-get clean && sudo journalctl --vacuum-size=100M && sudo apt-get autoremove --purge -y && df -h /
```

找出正在增长的大文件:

```bash
sudo find / -xdev -type f -size +50M -printf '%10s  %TY-%Tm-%Td  %p\n' 2>/dev/null | sort -rn | head -12
```

**本系统自身的占用约 300MB 封顶**(venv 74MB + 数据库 + 日志上限 15MB),数据保留期已调到 90 天。

### 5.3 内存

917MB 物理内存 + 458MB zram(压缩内存交换,**不占磁盘**)。本服务实测占 70–90MB。

```bash
free -h && zramctl && systemctl show thesis-watcher -p MemoryCurrent
```

systemd 里设了保护:`MemoryHigh=320M` 是软限流,`MemoryMax=512M` 是防失控的兜底。

### 5.4 服务起不来

```bash
sudo systemctl status thesis-watcher --no-pager -l
```

```bash
journalctl -u thesis-watcher -n 80 --no-pager
```

```bash
cd ~/thesis-watcher && ./.venv/bin/python -m app.main --check-config
```

---

## 六、它是怎么判断的

### 6.1 处理流水线

```
抓取 → 标准化 → 去重 → 识别标的 → 提取事件
     → 判定来源可靠度 → 与投资论点比对 → 判断材料性
     → 评估置信度 → 更新论点历史 → 必要时告警
```

### 6.2 四级分类

| 级别 | 含义 | Telegram |
|---|---|---|
| `INFO` | 普通新闻,不触及论点 | 永不推送 |
| `WATCH` | 可能有影响,但证据不足或过早 | 进日报 |
| `CRITICAL` | 有实质证据表明核心假设可能正在破裂 | **立即推送** |
| `POSITIVE` | 实质性强化了论点 | 进日报;特别重大的立即推送 |

### 6.3 来源分级

可靠度是这个系统的核心机制,不是装饰:

| 级别 | 例子 | 权限 |
|---|---|---|
| **一级** | SEC EDGAR、公司官方 IR、FDA/NRC/FCC 等监管机构 | **单独就能触发严重级** |
| **二级** | 路透、彭博、FT、WSJ、CNBC | **两家独立即可触发** |
| **三级** | Seeking Alpha、DigiTimes、行业媒体 | 只能作为佐证,不能单独触发 |
| **四级** | Reddit、X、论坛 | **只作为线索,永远不能升级。没有例外。** |

### 6.4 严重级的三条证据规则

一条告警要成为 `CRITICAL`,**必须**满足以下之一:

- **规则 A** —— 一手来源证实(公司备案、官方发布、监管机构公告)
- **规则 B** —— **两家独立**的二级来源报道同一事件(两条路透链接算一家,不算两家)
- **规则 C** —— 一个极高可信度来源 **加上** 客观重大的事件类型(指引下调、合同取消、监管禁令、临床失败、重大客户流失……)且严重度足够高

三条都不满足,分析器给出的 `CRITICAL` 会被**降级为 `WATCH`**,降级原因存在事件记录里。

**升级机制:** 当第二家独立媒体后来证实了同一件事,已存的事件会被重新评估并可以升级 —— 而且**不会为同一个故事再发一条告警**,除非它真的升级了。

### 6.5 评分机制

见 [2.4](#24-评分怎么理解)。核心是三重保护:

1. **证据门槛** —— 只有被允许动分的级别、且来源可靠度和置信度都够,才可能动分
2. **单事件上限** —— 任何单条新闻最多动 12 分
3. **每日上限** —— 一天累计跌不超过 20 分、涨不超过 12 分

### 6.6 去重

同一个故事会在几分钟内从路透、CNBC、雅虎、Google News 各来一遍。系统把它们归入同一个「故事组」,**告警针对组、不针对文章**。后到的文章成为**佐证**,而不是第二条告警。

三层去重,从便宜到贵:URL 指纹 → 标题指纹(去掉媒体后缀)→ 标题相似度(Jaccard)。

### 6.7 LLM 的角色

**模型是输入,不是权威。** 它的输出会被:

- **数值钳制** —— 超出范围的分数被截断,INFO 强制不动分
- **交易语言清洗** —— 任何「买入/卖出/做空/加杠杆/目标价」都会被剥除
- **证据规则复核** —— 不管模型说什么,A/B/C 规则照样执行

没有 API key 的话,系统会自动降级成内置的确定性关键词分析器 —— 判断更浅,但**所有护栏一个不少**。

### 6.8 中文化

两层:

1. **模板文字** —— 全部来自 `app/i18n.py` 的词条表
2. **内容本身** —— 提示词里要求模型直接用中文写摘要、受影响论点、判断理由

**兜底机制**(`app/localiser.py`):新闻标题和内置分析器的输出是英文的,这部分会在**写入数据库前**送给模型翻译,并永久缓存(同一句话一辈子只翻一次)。翻译失败一律保留原文 —— **翻译出问题绝不能让你收不到告警**。

有意**不翻译**的:`CRITICAL` / `WATCH` 等级别标识、事件类型。那些是存进数据库、被 `/critical` 等命令查询的机器标识,翻了查询会失效。所以级别显示成 `严重 (CRITICAL)`,**你看到的和你能搜的是一致的**。

---

## 七、从零重建

万一服务器没了,或者要换一台机器。

### 7.1 前提

- 一台**境外** Ubuntu 22.04/24.04 服务器(大陆机房连不上路透、SEC)
- 至少 **1.5GB 可用磁盘**、1GB 内存
- 一个 GitHub fine-grained token(权限:本仓库 Contents = Read)

### 7.2 步骤

**1. 让机器能拉代码**

```bash
git config --global credential.helper store
```

```bash
git clone https://github.com/viking-114/stock-thesis-watcher.git
```

**2. 装**

```bash
cd ~/thesis-watcher && ./scripts/install-native.sh
```

自动完成:检查磁盘 → 找 Python → 建 venv 装依赖 → 建 `.env` → **先校验配置再装服务** → 装 systemd 单元并设开机自启 → 加备份和健康探测的 cron。

**3. 填密钥**

```bash
 cat > ~/thesis-watcher/.env <<'EOF'
TELEGRAM_BOT_TOKEN=你的token
TELEGRAM_CHAT_ID=<YOUR_CHAT_ID>
OPENAI_API_KEY=你的key
LLM_BASE_URL=
NEWS_API_KEY=
CONTACT_EMAIL=you@example.com
APP_TIMEZONE=Asia/Shanghai
LOG_LEVEL=INFO
DATABASE_PATH=
EOF
```

> **开头那个空格是故意的** —— Ubuntu 默认 `HISTCONTROL=ignoreboth`,以空格开头的命令不会进 `~/.bash_history`,你的密钥不会留在历史记录里。
> `LLM_BASE_URL`、`NEWS_API_KEY`、`DATABASE_PATH` **必须留空**,留空才走正确的默认值。

```bash
chmod 600 ~/thesis-watcher/.env
```

**4. 启动**

```bash
cd ~/thesis-watcher && ./.venv/bin/python -m app.main --check-config
```

确认 `LLM enabled: True` 和 `Telegram enabled: True`,然后:

```bash
sudo systemctl start thesis-watcher && sleep 25 && sudo systemctl status thesis-watcher --no-pager
```

**5. 恢复数据(如果有备份)**

```bash
sudo systemctl stop thesis-watcher && tar -xzf 备份文件.tar.gz && cp thesis-watcher-*/thesis_watcher.db data/ && sudo systemctl start thesis-watcher
```

### 7.3 重新配自动部署

在新服务器上:

```bash
cd ~/thesis-watcher; ssh-keygen -t ed25519 -N "" -C "github-actions" -f ~/.ssh/tw_deploy -q; cat ~/.ssh/tw_deploy.pub >> ~/.ssh/authorized_keys; chmod 600 ~/.ssh/authorized_keys; IP=$(curl -fsS https://api.ipify.org); echo "VPS_HOST=$IP"; echo "VPS_USER=$(id -un)"; echo "VPS_PATH=$(pwd)"; echo "--- VPS_KNOWN_HOSTS ---"; ssh-keyscan "$IP" 2>/dev/null | grep ssh-ed25519; echo "--- VPS_SSH_KEY ---"; cat ~/.ssh/tw_deploy
```

把输出填进 GitHub → **Settings → Secrets and variables → Actions**,五个 secret:

`VPS_HOST` `VPS_USER` `VPS_PATH` `VPS_KNOWN_HOSTS` `VPS_SSH_KEY`

⚠️ **不要从截图转录 `VPS_KNOWN_HOSTS`。** base64 里 `w` 和 `W` 肉眼难分,错一个字符就会 `Host key verification failed`。直接从终端复制文本。

### 7.4 服务器建议做的两件事(与本项目无关但很重要)

限制 systemd 日志大小:

```bash
sudo mkdir -p /etc/systemd/journald.conf.d && printf '[Journal]\nSystemMaxUse=200M\nSystemMaxFileSize=20M\nMaxRetentionSec=2week\n' | sudo tee /etc/systemd/journald.conf.d/99-size.conf && sudo systemctl restart systemd-journald
```

小内存机器加 zram(压缩内存交换,不占磁盘):

```bash
sudo apt-get install -y systemd-zram-generator && printf '[zram0]\nzram-size = min(ram / 2, 512)\ncompression-algorithm = zstd\n' | sudo tee /etc/systemd/zram-generator.conf && sudo systemctl daemon-reload && sudo systemctl start systemd-zram-setup@zram0.service
```

---

## 八、安全须知

- **`.env` 永远不提交。** `.gitignore` 排除了它,CI 里还有一道守卫:一旦发现 `.env`、数据库文件、或长得像 token/API key 的东西被提交,**构建直接失败**。
- **日志不会泄露密钥。** 日志器会主动脱敏,即使密钥意外出现在异常信息里也会被替换成 `***`。
- **配置文件里没有任何密钥**,有一个测试专门检查这件事。
- **备份不含 `.env`**,这是刻意设计。
- **服务以普通用户运行**,systemd 里做了文件系统收紧,只有 `data/` 和 `logs/` 可写。
- **Telegram 命令有鉴权**,只有 `TELEGRAM_CHAT_ID` 那个账号能用,未授权的尝试会被记录并拒绝。
- **项目里没有任何券商凭据**,因为压根没有交易代码可以用它。

**密钥泄露了怎么办:** BotFather 发 `/revoke` 换 Telegram token;OpenAI 后台轮换 key;改 `.env` 后 `sudo systemctl restart thesis-watcher`。**如果误提交过,不要以为改历史就够了 —— 推上去的东西一律当作已公开,直接换掉。**

---

## 九、文件地图

```
thesis-watcher/
├── config/
│   ├── thesis.yaml          ★ 投资论点。加减股票、改论点只动这里
│   └── config.yaml          ★ 运行参数、来源分级、告警阈值
├── app/
│   ├── main.py              入口,命令行模式
│   ├── config.py            配置加载与校验
│   ├── scheduler.py         定时任务、扫描周期、日报
│   ├── thesis_engine.py     ★ 标的归属、证据门槛、主流水线
│   ├── scoring.py           评分变动与上限
│   ├── dedup.py             跨媒体故事去重
│   ├── reliability.py       域名 → 级别 → 可靠度
│   ├── llm/
│   │   ├── analyzer.py      模型客户端 + 离线兜底分析器
│   │   └── prompts.py       提示词
│   ├── localiser.py         翻译兜底(带数据库缓存)
│   ├── i18n.py              ★ 中文词条表
│   ├── formatting.py        Telegram 消息模板
│   ├── telegram_bot.py      告警发送 + 只读命令
│   ├── health.py            运行状况与看门狗
│   ├── database.py          SQLite
│   └── sources/             数据源(SEC / IR / RSS / NewsAPI)
├── scripts/
│   ├── install-native.sh    ★ 原生安装(systemd + venv)
│   ├── deploy.sh            ★ 安全更新(自动识别部署模式)
│   ├── backup.sh            备份
│   ├── healthcheck.sh       体检
│   └── vps-setup.sh         Docker 模式的安装(本部署未使用)
├── deploy/
│   └── thesis-watcher.service   systemd 单元模板
├── data/                    数据库(不提交)
├── logs/                    日志(不提交)
├── tests/                   229 个测试
├── .github/workflows/
│   └── ci-cd.yml            测试 + 构建 + 自动部署
├── .env                     ★ 密钥(不提交)
├── README.md                  英文主文档(详细架构说明)
└── README.zh-CN.md            中文操作与运维文档
```

---

## 它永远不会做的事

不会自动交易、不会连接券商、不会下单、不会建议杠杆、不会只看股价就反应、不会把每篇文章都推给你、不会把社交媒体传言当作既成事实。

模型的输出结构里**根本没有放交易观点的字段**,而且任何交易指令性文字都会在存储和推送前被剥除。

**本项目不构成投资建议。** 见 [LICENSE](LICENSE)。
