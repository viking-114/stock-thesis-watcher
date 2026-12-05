"""Message catalogue.

Output language is configuration (``app.language`` in config.yaml), not a
hardcoded assumption. Two things follow from the setting:

* every static label in :mod:`app.formatting` comes from the catalogue below;
* the LLM is instructed to write its free-text fields (event summary, affected
  assumption, reasoning) in the same language, so an alert reads as one voice
  rather than a Chinese frame around English prose.

Adding a language means adding a column to ``CATALOGUE`` — no code changes.
"""

from __future__ import annotations

DEFAULT_LANGUAGE = "en"

# Human-readable names handed to the LLM in the prompt.
LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "zh-CN": "Simplified Chinese (简体中文)",
    "zh-TW": "Traditional Chinese (繁體中文)",
    "ja": "Japanese (日本語)",
}

CATALOGUE: dict[str, dict[str, str]] = {
    # ---- alert -------------------------------------------------------------
    "alert.title.critical":  {"en": "THESIS ALERT",   "zh-CN": "投资论点告警"},
    "alert.title.update":    {"en": "THESIS UPDATE",  "zh-CN": "投资论点更新"},
    "field.ticker":          {"en": "Ticker",         "zh-CN": "标的"},
    "field.level":           {"en": "Level",          "zh-CN": "级别"},
    "field.confidence":      {"en": "Confidence",     "zh-CN": "置信度"},
    "field.severity":        {"en": "Severity",       "zh-CN": "严重度"},
    "field.thesis_score":    {"en": "Thesis Score",   "zh-CN": "论点评分"},
    "section.event":         {"en": "Event",              "zh-CN": "事件"},
    "section.affected":      {"en": "Affected Thesis",    "zh-CN": "受影响的论点"},
    "section.why":           {"en": "Why It Matters",     "zh-CN": "为何重要"},
    "section.assessment":    {"en": "Assessment",         "zh-CN": "判断"},
    "section.sources":       {"en": "Sources",            "zh-CN": "信息来源"},
    "field.action":          {"en": "Action",             "zh-CN": "建议动作"},
    "alert.disclaimer": {
        "en": "Thesis monitoring only. Not a trade instruction.",
        "zh-CN": "仅用于投资论点监控,不构成任何交易指令。",
    },
    "alert.no_summary":      {"en": "(no summary)",   "zh-CN": "(无摘要)"},
    "alert.no_sources":      {"en": "(no source links)", "zh-CN": "(无来源链接)"},
    "alert.more_sources":    {"en": "…and {n} more",  "zh-CN": "…另有 {n} 条"},

    # ---- classification levels --------------------------------------------
    "level.CRITICAL":        {"en": "CRITICAL", "zh-CN": "严重"},
    "level.WATCH":           {"en": "WATCH",    "zh-CN": "观察"},
    "level.POSITIVE":        {"en": "POSITIVE", "zh-CN": "利好"},
    "level.INFO":            {"en": "INFO",     "zh-CN": "普通"},

    # ---- nature of the impact ---------------------------------------------
    "nature.structural": {
        "en": "Potentially structural.",
        "zh-CN": "可能属于结构性问题。",
    },
    "nature.temporary": {
        "en": "Appears temporary / cyclical.",
        "zh-CN": "看起来是临时性或周期性的。",
    },
    "nature.unclear": {
        "en": "Nature unclear — needs confirmation.",
        "zh-CN": "性质尚不明确,需要进一步确认。",
    },

    # ---- recommended action -----------------------------------------------
    "action.review_position": {"en": "REVIEW POSITION", "zh-CN": "需要复核持仓"},
    "action.monitor":         {"en": "MONITOR",         "zh-CN": "持续观察"},
    "action.no_action":       {"en": "NO ACTION",       "zh-CN": "无需动作"},

    # ---- score band labels (from thesis.yaml score_bands) ------------------
    "band.STRONG":           {"en": "STRONG",   "zh-CN": "稳固"},
    "band.NORMAL":           {"en": "NORMAL",   "zh-CN": "常规"},
    "band.WATCH":            {"en": "WATCH",    "zh-CN": "观察"},
    "band.REVIEW":           {"en": "REVIEW",   "zh-CN": "需复核"},
    "band.POSSIBLE_FAILURE": {"en": "POSSIBLE FAILURE", "zh-CN": "论点可能失效"},

    # ---- runtime status strings shown by /status and /health --------------
    "state.ok":              {"en": "ok",       "zh-CN": "正常"},
    "state.error":           {"en": "ERROR",    "zh-CN": "异常"},
    "state.connected":       {"en": "connected", "zh-CN": "已连接"},
    "state.telegram_off":    {"en": "disabled (no token/chat id)",
                              "zh-CN": "未启用(缺少 token 或 chat id)"},
    "state.invalid_token":   {"en": "invalid token", "zh-CN": "token 无效"},
    "state.llm_off":         {"en": "disabled (heuristic analyzer)",
                              "zh-CN": "未启用(改用内置分析器)"},
    "state.llm_on":          {"en": "configured ({model})",
                              "zh-CN": "已启用({model})"},
    "state.not_configured":  {"en": "not configured", "zh-CN": "未配置"},

    # ---- score -------------------------------------------------------------
    "score.unchanged":       {"en": "unchanged", "zh-CN": "无变化"},

    # ---- daily summary -----------------------------------------------------
    "summary.title":         {"en": "Daily Thesis Watch", "zh-CN": "每日投资论点监控"},
    "summary.critical":      {"en": "CRITICAL (last 24h)", "zh-CN": "严重事件(近 24 小时)"},
    "summary.score_changes": {"en": "Score changes",      "zh-CN": "评分变动"},
    "summary.watch":         {"en": "WATCH",              "zh-CN": "观察"},
    "summary.positive":      {"en": "POSITIVE",           "zh-CN": "利好"},
    "summary.nothing": {
        "en": "No material thesis developments in the last 24 hours.",
        "zh-CN": "过去 24 小时内没有实质性的论点变化。",
    },
    "summary.scores":        {"en": "Thesis scores",      "zh-CN": "当前论点评分"},
    "summary.earnings":      {"en": "Upcoming earnings",  "zh-CN": "即将公布财报"},
    "summary.system":        {"en": "System",             "zh-CN": "系统状态"},

    "summary.commands.title": {"en": "Commands", "zh-CN": "可用指令"},
    "summary.commands.body": {
        "en": (
            "/status system health    /scores thesis scores\n"
            "/watch WATCH events      /critical CRITICAL events\n"
            "/portfolio holdings      /health source status\n"
            "/ticker NVDA — thesis, score and history for one ticker"
        ),
        "zh-CN": (
            "/status 系统状态      /scores 论点评分\n"
            "/watch 观察事件       /critical 严重事件\n"
            "/portfolio 持仓清单   /health 数据源状况\n"
            "/ticker NVDA —— 查看单只标的的论点、评分与历史"
        ),
    },

    # ---- health ------------------------------------------------------------
    "health.alert.title": {"en": "WATCHER HEALTH ALERT", "zh-CN": "监控系统健康告警"},
    "health.alert.body": {
        "en": "The monitoring system may not be functioning correctly.",
        "zh-CN": "监控系统可能未在正常运行。",
    },
    "health.last_scan":      {"en": "Last successful scan", "zh-CN": "上次成功扫描"},
    "health.uptime":         {"en": "Uptime",               "zh-CN": "运行时长"},
    "health.recovered.title": {"en": "Watcher recovered",   "zh-CN": "监控系统已恢复"},
    "health.recovered.body": {
        "en": "Scanning has resumed normally. Uptime: {uptime}",
        "zh-CN": "扫描已恢复正常。运行时长:{uptime}",
    },
    "health.title":          {"en": "Health",               "zh-CN": "健康状况"},
    "health.last_scans":     {"en": "Last scans",           "zh-CN": "各类扫描的最近时间"},
    "health.sources":        {"en": "Sources",              "zh-CN": "数据源"},
    "health.recent_errors":  {"en": "Recent errors",        "zh-CN": "近期错误"},
    "health.failures":       {"en": "({n} consecutive failures)", "zh-CN": "(连续失败 {n} 次)"},

    # ---- health issues (watchdog alert and /health) -----------------------
    "health.issue.database": {
        "en": "Database is not responding.",
        "zh-CN": "数据库无响应。",
    },
    "health.issue.no_scan_since_start": {
        "en": "No successful scan since startup ({ago}).",
        "zh-CN": "自启动以来没有一次成功扫描({ago})。",
    },
    "health.issue.stale_scan": {
        "en": "No successful scan for {duration} (threshold {minutes}m).",
        "zh-CN": "已有 {duration} 没有成功扫描(阈值 {minutes} 分钟)。",
    },
    "health.issue.stale_sec": {
        "en": "No successful SEC scan for {duration}.",
        "zh-CN": "已有 {duration} 没有成功的 SEC 扫描。",
    },
    "health.issue.degraded": {
        "en": "{n} source(s) degraded: {names}",
        "zh-CN": "{n} 个数据源异常:{names}",
    },
    "summary.degraded":  {"en": "Degraded: {names}", "zh-CN": "异常数据源:{names}"},
    "summary.llm_off": {
        "en": "LLM disabled — heuristic analysis only",
        "zh-CN": "语义分析模型未启用 —— 仅使用内置分析器",
    },

    # ---- status ------------------------------------------------------------
    "status.title":          {"en": "Thesis Watcher status", "zh-CN": "监控系统状态"},
    "status.started":        {"en": "Started",               "zh-CN": "启动时间"},
    "status.tickers":        {"en": "Monitored tickers",     "zh-CN": "监控标的数"},
    "status.last_sec":       {"en": "Last SEC scan",         "zh-CN": "上次 SEC 扫描"},
    "status.last_news":      {"en": "Last news scan",        "zh-CN": "上次新闻扫描"},
    "status.database":       {"en": "Database",              "zh-CN": "数据库"},
    "status.telegram":       {"en": "Telegram",              "zh-CN": "Telegram"},
    "status.llm":            {"en": "LLM",                   "zh-CN": "语义分析模型"},
    "status.sources_ok":     {"en": "Sources healthy",       "zh-CN": "健康数据源"},
    "status.events_24h":     {"en": "Events (24h)",          "zh-CN": "24 小时事件数"},
    "status.alerts_24h":     {"en": "Alerts sent (24h)",     "zh-CN": "24 小时告警数"},

    # ---- commands ----------------------------------------------------------
    "cmd.scores.title":      {"en": "Thesis scores",     "zh-CN": "论点评分"},
    "cmd.scores.empty":      {"en": "No thesis scores recorded yet.",
                              "zh-CN": "尚未记录任何论点评分。"},
    "cmd.scores.legend": {
        "en": "80-100 strong · 70-79 normal · 55-69 watch · 40-54 review · &lt;40 possible failure",
        "zh-CN": "80-100 稳固 · 70-79 常规 · 55-69 观察 · 40-54 需复核 · &lt;40 论点可能失效",
    },
    "cmd.portfolio.title":   {"en": "Monitored portfolio", "zh-CN": "监控中的持仓"},
    "cmd.watch.title":       {"en": "WATCH events (7 days)", "zh-CN": "观察级事件(近 7 天)"},
    "cmd.critical.title":    {"en": "CRITICAL events (30 days)",
                              "zh-CN": "严重级事件(近 30 天)"},
    "cmd.empty":             {"en": "Nothing recorded.", "zh-CN": "暂无记录。"},
    "cmd.ticker.score":      {"en": "Thesis score",      "zh-CN": "论点评分"},
    "cmd.ticker.thesis":     {"en": "Thesis",            "zh-CN": "投资论点"},
    "cmd.ticker.assumptions": {"en": "Critical assumptions", "zh-CN": "关键假设"},
    "cmd.ticker.history":    {"en": "Score history",     "zh-CN": "评分历史"},
    "cmd.ticker.events":     {"en": "Recent events",     "zh-CN": "近期事件"},
    "cmd.ticker.no_events":  {"en": "No events recorded yet.", "zh-CN": "尚无事件记录。"},
    "cmd.ticker.usage":      {"en": "Usage: <code>/ticker NVDA</code>",
                              "zh-CN": "用法:<code>/ticker NVDA</code>"},
    "cmd.ticker.unknown": {
        "en": "{ticker} is not monitored. Monitored: {list}",
        "zh-CN": "{ticker} 不在监控范围内。当前监控:{list}",
    },
    "cmd.unauthorised":      {"en": "Not authorised.", "zh-CN": "未授权。"},
    "cmd.help": {
        "en": (
            "<b>Thesis Watcher</b>\n\n"
            "/status — system health summary\n"
            "/portfolio — monitored tickers\n"
            "/scores — current thesis scores\n"
            "/watch — open WATCH events\n"
            "/critical — recent CRITICAL events\n"
            "/ticker NVDA — thesis, score and recent events\n"
            "/health — uptime, scans, source status\n\n"
            "<i>Monitoring only. This bot cannot and will not trade.</i>"
        ),
        "zh-CN": (
            "<b>投资论点监控系统</b>\n\n"
            "/status — 系统运行状态\n"
            "/portfolio — 监控中的标的\n"
            "/scores — 当前论点评分\n"
            "/watch — 待观察事件\n"
            "/critical — 近期严重事件\n"
            "/ticker NVDA — 某只标的的论点、评分与近期事件\n"
            "/health — 运行时长、扫描情况、数据源状态\n\n"
            "<i>本系统仅做监控,不具备也不会执行任何交易。</i>"
        ),
    },
    "test.message": {
        "en": "✅ <b>Thesis Watcher</b>\nTest message — Telegram is configured correctly.",
        "zh-CN": "✅ <b>投资论点监控系统</b>\n测试消息 —— Telegram 配置正确。",
    },

    # ---- evidence notes (shown under "Assessment" in every alert) ----------
    "evidence.rule_a": {
        "en": "Rule A: primary source confirmation ({detail})",
        "zh-CN": "规则 A:已获一手来源证实({detail})",
    },
    "evidence.rule_a.material": {
        "en": " — material filing form.",
        "zh-CN":" —— 属于重大披露表格。",
    },
    "evidence.rule_b": {
        "en": "Rule B: {n} independent Tier-2 sources ({domains}).",
        "zh-CN": "规则 B:{n} 家独立的二级来源相互印证({domains})。",
    },
    "evidence.rule_c": {
        "en": ("Rule C: high-reliability source (score {score}) reporting a materially "
               "significant event type '{event_type}' at severity {severity}."),
        "zh-CN": ("规则 C:高可靠度来源(评分 {score})报道了实质性重大事件类型 "
                  "'{event_type}',严重度 {severity}。"),
    },
    "evidence.tier4_only": {
        "en": "Only Tier 4 (social/forum) sources — discovery signal, not evidence.",
        "zh-CN": "仅有四级来源(社交媒体/论坛)—— 属于线索,不构成证据。",
    },
    "evidence.insufficient": {
        "en": "Evidence insufficient for CRITICAL: {reasons}.",
        "zh-CN": "证据不足以判定为严重级:{reasons}。",
    },
    "evidence.missing.primary": {"en": "no primary source", "zh-CN": "缺少一手来源"},
    "evidence.missing.tier2": {
        "en": "{have}/{need} independent Tier-2 sources",
        "zh-CN": "独立二级来源只有 {have}/{need} 家",
    },
    "evidence.missing.material": {
        "en": "event type '{event_type}' is not on the material list",
        "zh-CN": "事件类型 '{event_type}' 不在实质性事件清单内",
    },
    "evidence.downgraded": {
        "en": "Downgraded CRITICAL -> WATCH. {reason}",
        "zh-CN": "已从「严重」降级为「观察」(CRITICAL -> WATCH)。{reason}",
    },
    "evidence.thresholds": {
        "en": "thresholds not met: {detail}",
        "zh-CN": "未达到阈值:{detail}",
    },
    "evidence.escalated": {
        "en": " (escalated on new corroboration)",
        "zh-CN": " (因出现新的独立印证而升级)",
    },
    "evidence.enforcement_off": {
        "en": " (evidence enforcement disabled)",
        "zh-CN": " (证据校验已被关闭)",
    },

    # ---- durations ---------------------------------------------------------
    "time.never":            {"en": "never",   "zh-CN": "从未"},
    "time.ago":              {"en": "{d} ago", "zh-CN": "{d}前"},
    "time.day":              {"en": "d",       "zh-CN": "天"},
    "time.hour":             {"en": "h",       "zh-CN": "小时"},
    "time.minute":           {"en": "m",       "zh-CN": "分钟"},
    "time.second":           {"en": "s",       "zh-CN": "秒"},
}


class Translator:
    """Looks a key up in the catalogue, falling back to English then the key."""

    def __init__(self, language: str = DEFAULT_LANGUAGE) -> None:
        self.language = language if language in supported_languages() else DEFAULT_LANGUAGE

    def __call__(self, key: str, **kwargs: object) -> str:
        entry = CATALOGUE.get(key)
        if entry is None:
            return key
        text = entry.get(self.language) or entry.get(DEFAULT_LANGUAGE) or key
        return text.format(**kwargs) if kwargs else text

    @property
    def is_cjk(self) -> bool:
        """CJK output drops the spaces that Latin text needs around separators."""
        return self.language.startswith(("zh", "ja", "ko"))

    def language_name(self) -> str:
        return LANGUAGE_NAMES.get(self.language, self.language)


def supported_languages() -> set[str]:
    langs: set[str] = {DEFAULT_LANGUAGE}
    for entry in CATALOGUE.values():
        langs.update(entry.keys())
    return langs


def get_translator(language: str | None = None) -> Translator:
    return Translator(language or DEFAULT_LANGUAGE)
