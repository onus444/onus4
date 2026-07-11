"""Discord reporting: per-niche channels, rate-limited webhook clients, and
fee-transparent embeds.

Architecture
------------
* One ``_WebhookClient`` per unique webhook URL. Each owns a bounded message
  queue drained by a daemon thread behind a sliding-window rate limiter
  (Discord allows ~30 messages/minute per webhook). The trading loop only
  ever enqueues — it never blocks on Discord and a Discord outage can never
  affect trading.
* Routing is by niche name: each niche posts to its own channel
  (``DISCORD_WEBHOOK_{NICHE}``); system events (Guardian, pulse, AI
  human-action suggestions) go to ``DISCORD_SYSTEM_WEBHOOK``. A niche with
  no webhook of its own falls back to the system channel with a niche label
  — messages are never silently dropped.
* Queue overflow drops the OLDEST non-critical message (pulse, scan
  summaries) with a logged warning; bets, fills, and settlements are never
  dropped. Guardian events bypass the queue entirely and post synchronously.
* The prediction embed renders the edge engine's actual fee math (attached
  to every EdgeDecision as ``detail["fee_math"]``) — exact values from
  fees.py, never recomputed approximations.

A plain webhook (requests.post) instead of discord.py: no event loop, no
gateway connection, no extra dependency — embeds are all a reporter needs.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from enum import Enum

import requests

from config import cfg_get
from core.timefmt import fmt_central, fmt_footer, fmt_relative, from_epoch, now_utc
from reporting.embeds import prediction_card, pulse_card, settlement_card

log = logging.getLogger(__name__)


class MessagePriority(Enum):
    """Sprint 5 (Addendum C): messages are tiered by criticality, not just
    type. Under a burst the queue sheds the LOWEST priority first; CRITICAL is
    never dropped."""
    CRITICAL = 1   # bets, fills, settlements, Guardian events, errors
    HIGH = 2       # predictions, AI reasoning, data wishlists
    NORMAL = 3     # discovery/prioritization summaries, learnings
    LOW = 4        # hourly rollups, status pulses, heartbeats


# Per-priority sub-queue caps. CRITICAL is generous so it never overflows under
# normal load; LOW is the first to shed.
_PRIORITY_CAPS = {
    MessagePriority.CRITICAL: 200,
    MessagePriority.HIGH: 100,
    MessagePriority.NORMAL: 50,
    MessagePriority.LOW: 20,
}
# Drain order: most important first.
_DRAIN_ORDER = [MessagePriority.CRITICAL, MessagePriority.HIGH,
                MessagePriority.NORMAL, MessagePriority.LOW]

# Embed colors (decimal RGB).
GOOD = 0x2ECC71     # bets, profitable settlements
WARN = 0xF39C12     # breaker tripped, break-even
BAD = 0xE74C3C      # losses, guardian events
INFO = 0x3498DB     # pulse, scan summaries
EDGE = 0x9B59B6     # edge/fee math (passes)
AI = 0x1ABC9C       # AI events

_RULE = "─" * 30

# Sprint 5 (section 5b): the Data Acquisition Prompt. When the researcher returns
# data_wishlist items, an operator-facing message can be composed with this
# prompt (called at most once per unique (niche, what) per 24h — the same dedup
# the data_wishlist embed enforces). A composer hook may be wired on the reporter
# (``self.data_request_composer``); absent one, the structured fields below are
# rendered directly. The text is preserved verbatim so the bot communicates in
# the plain, respectful English the operator expects.
DATA_ACQUISITION_PROMPT = """\
You are writing a Discord message to the system operator describing a data source the
prediction system needs. Be concrete and action-oriented. The operator should be able
to read your message and know exactly what to do.

You receive:
- niche: which niche needs this
- what: the data source identified
- why: the analyst's reasoning
- past_calibration_data: numeric evidence from memory (Brier score, sample count,
  specific markets where this data would have helped)
- existing_sources: data sources we already have, for comparison

Compose:
- A clear one-line title: "Data Source Needed: [Name]"
- A 2-3 sentence "Why this matters" paragraph citing specific calibration data.
- Step-by-step acquisition: numbered list, 1-5 steps, exact URLs, exact env var names.
- Expected impact: one sentence with a Brier-improvement estimate if possible.
- Estimated time investment: e.g. "5 minutes (free registration)" or "30 minutes
  (paid API, $10/mo trial)".

Keep the tone professional and respectful of the operator's time. No hype. If the
data source is expensive or complex, say so honestly.

Respond ONLY through the compose_data_request tool."""


def _render_evidence(evidence) -> list[str]:
    """Defend against the AI returning a string when the schema asks for a list.
    Splits on common delimiters if it's a single string."""
    if evidence is None:
        return []
    if isinstance(evidence, (list, tuple)):
        return [str(s).strip() for s in evidence if str(s).strip()]
    if isinstance(evidence, str):
        s = evidence.strip()
        if not s:
            return []
        for sep in ["\n", "; ", " • ", " · ", "; "]:
            if sep in s:
                return [p.strip() for p in s.split(sep) if p.strip()]
        return [s]
    return [str(evidence)]


def _ts(t: float | None = None) -> str:
    """Full Central-time stamp for human display (UTC stays internal-only)."""
    return fmt_central(from_epoch(t) if t else now_utc())


def _footer_ts(t: float | None = None) -> str:
    """Compact Central stamp for embed footers: 'Jun 13 6:14:31 AM CDT'."""
    return fmt_footer(from_epoch(t) if t else now_utc())


def _money(v) -> str:
    """Compact USD: 32400 → '$32K', 1260000 → '$1.26M', 480 → '$480'."""
    try:
        n = float(v or 0)
    except (TypeError, ValueError):
        return "$0"
    if abs(n) >= 1_000_000:
        return f"${n / 1_000_000:.2f}M"
    if abs(n) >= 1_000:
        return f"${n / 1_000:.0f}K"
    return f"${n:.0f}"


def _cents(v) -> str:
    """A [0,1] YES price as cents: 0.15 → '15¢'."""
    if v is None:
        return "—"
    return f"{round(float(v) * 100)}¢"


def _rel_time(t: float | None) -> str:
    """'Jun 14 1:00 PM CDT (in 2h 14m)' for an epoch timestamp (Central)."""
    if not t:
        return "unknown"
    return fmt_relative(from_epoch(t))


def _to_epoch(value) -> float | None:
    """Normalize an ISO-UTC string or epoch number to a float epoch, or None."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    import datetime
    try:
        return datetime.datetime.fromisoformat(
            str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


class _WebhookClient:
    """One webhook URL: sliding-window rate limiter + priority sub-queues +
    daemon drain thread.

    Sprint 5 (Addendum C): a single FIFO queue dropped the oldest non-critical
    message under a burst. Now there is one bounded deque per ``MessagePriority``
    drained most-important-first. When room must be made, the LOWEST-priority
    message in the queue is dropped — a CRITICAL message bumps a LOW one rather
    than the other way around, and an all-CRITICAL backlog blocks the incoming
    CRITICAL briefly (``block_timeout``) instead of ever dropping it."""

    def __init__(self, url: str, max_queue: int = 50, rate_limit: int = 30,
                 window_seconds: float = 60.0, autostart: bool = True,
                 block_timeout: float = 10.0, min_send_interval: float = 0.0,
                 max_retries_429: int = 4, max_retry_sleep: float = 5.0) -> None:
        self.url = url
        # Total soft capacity across all priorities (per-priority caps also
        # apply). Saturation triggers priority-aware shedding.
        self.max_queue = max_queue
        self.rate_limit = rate_limit
        self.window_seconds = window_seconds
        self.block_timeout = block_timeout
        # Minimum spacing between consecutive sends. Discord's per-webhook
        # SHORT-TERM burst bucket is tighter than our 30/60s window, so firing a
        # whole marketing thread back-to-back gets some messages 429'd; a small
        # gap keeps every message under that bucket. Default 0 (off) so tests
        # that drain synchronously are unaffected; production sets it.
        self.min_send_interval = min_send_interval
        # On a 429 (Discord and our limiter disagreeing), honor Discord's
        # retry_after and re-send rather than dropping the payload — a marketing
        # message must not silently vanish under a burst.
        self.max_retries_429 = max_retries_429
        self.max_retry_sleep = max_retry_sleep
        self.queues: dict[MessagePriority, deque] = {
            p: deque() for p in MessagePriority}
        self._sent_at: list[float] = []             # monotonic send times
        self._cv = threading.Condition()
        # Set on clean shutdown so the drain thread exits instead of running
        # forever (a daemon thread otherwise survives any non-exiting parent).
        self.stop_event = threading.Event()
        # Burst-warning throttle: at most one WARN per 60s regardless of volume.
        self._dropped_in_window = 0
        self._last_drop_warning = 0.0
        self._thread: threading.Thread | None = None
        if autostart:
            self._thread = threading.Thread(
                target=self._drain_loop, daemon=True,
                name=f"discord-webhook-{abs(hash(url)) % 10000}")
            self._thread.start()

    # ----------------------------------------------------------- public
    def enqueue(self, payload: dict, critical: bool = False,
                priority: "MessagePriority | None" = None) -> None:
        if priority is None:
            priority = (MessagePriority.CRITICAL if critical
                        else MessagePriority.NORMAL)
        with self._cv:
            if not self._admit_locked(priority):
                return                          # shed (a low-priority message)
            self.queues[priority].append(payload)
            self._cv.notify()

    def send_now(self, payload: dict) -> None:
        """Bypass the queue and rate limiter (Guardian events). Synchronous;
        still records the send so the rate window stays accurate."""
        self._post(payload)

    # ---------------------------------------------------------- internal
    def _total_locked(self) -> int:
        return sum(len(q) for q in self.queues.values())

    def _admit_locked(self, priority: "MessagePriority") -> bool:
        """Decide whether a message of ``priority`` can be admitted, making room
        by shedding lower-priority messages if needed. Returns False only when
        a non-critical message is dropped. Caller holds the lock."""
        cap = _PRIORITY_CAPS[priority]

        def has_room() -> bool:
            return (self._total_locked() < self.max_queue
                    and len(self.queues[priority]) < cap)

        if has_room():
            return True
        if self._evict_lower_locked(priority):
            return True
        if priority == MessagePriority.CRITICAL:
            # Never drop a CRITICAL: wait briefly for the drain worker to free a
            # slot, then admit regardless (exceed the bound rather than drop).
            self._cv.wait_for(has_room, timeout=self.block_timeout)
            return True
        # Non-critical with nothing less-important to shed → drop the incoming.
        self._note_drop_locked()
        return False

    def _evict_lower_locked(self, priority: "MessagePriority") -> bool:
        """Drop one message from the lowest-priority non-empty queue that is
        strictly LESS important than ``priority``. Returns True if one was
        dropped. Caller holds the lock."""
        for p in reversed(_DRAIN_ORDER):        # LOW → NORMAL → HIGH → CRITICAL
            if p.value <= priority.value:
                break                            # reached same/more important
            if self.queues[p]:
                self.queues[p].popleft()
                self._note_drop_locked()
                return True
        return False

    def _note_drop_locked(self) -> None:
        """Count a drop; emit at most one WARN per 60s. Caller holds the lock."""
        self._dropped_in_window += 1
        now = time.time()
        if now - self._last_drop_warning > 60:
            log.warning("discord: dropped %d messages in last 60s under burst",
                        self._dropped_in_window)
            self._dropped_in_window = 0
            self._last_drop_warning = now

    def _seconds_until_slot(self) -> float:
        """0.0 when a rate slot is free, else seconds until one frees up.
        Caller must hold the condition lock. This is the sliding-window ceiling
        only; the min-send-gap pacing lives in the real-time drain loop so the
        deterministic ``drain_pending`` flush (tests) still empties the queue."""
        now = time.monotonic()
        self._sent_at = [t for t in self._sent_at
                         if now - t < self.window_seconds]
        if len(self._sent_at) < self.rate_limit:
            return 0.0
        return self._sent_at[0] + self.window_seconds - now

    def _gap_wait_locked(self) -> float:
        """Seconds until the minimum inter-send gap elapses since the last send,
        so we never machine-gun the webhook into Discord's short-term burst
        limit. 0.0 when pacing is off or enough time has passed. Caller holds the
        lock. Applied by the daemon drain loop only (not the deterministic
        flush)."""
        if self.min_send_interval <= 0 or not self._sent_at:
            return 0.0
        return max(0.0, self._sent_at[-1] + self.min_send_interval
                   - time.monotonic())

    def _next_payload_locked(self):
        """Pop the highest-priority queued payload, or None. Caller holds lock."""
        for p in _DRAIN_ORDER:
            if self.queues[p]:
                return self.queues[p].popleft()
        return None

    @property
    def _queue(self) -> list:
        """Back-compat / introspection: all pending payloads in drain order."""
        out: list = []
        for p in _DRAIN_ORDER:
            out.extend(self.queues[p])
        return out

    def drain_pending(self) -> int:
        """Synchronously send everything queued that fits in the current rate
        window, highest priority first. Exposed for tests and deterministic
        flushing; the daemon thread does this continuously."""
        sent = 0
        while True:
            with self._cv:
                if self._total_locked() == 0 or self._seconds_until_slot() > 0:
                    return sent
                payload = self._next_payload_locked()
                self._cv.notify()               # a slot may free for a blocked CRITICAL
            self._post(payload)
            sent += 1

    def _drain_loop(self) -> None:
        while not self.stop_event.is_set():
            with self._cv:
                while self._total_locked() == 0 and not self.stop_event.is_set():
                    self._cv.wait(timeout=1.0)
                if self.stop_event.is_set() and self._total_locked() == 0:
                    return
                delay = max(self._seconds_until_slot(), self._gap_wait_locked())
                payload = None if delay > 0 else self._next_payload_locked()
                if payload is not None:
                    self._cv.notify()
            if payload is None:
                # On shutdown, don't wait out a rate-limit window — drop what we
                # can't send now and exit so the worker can't outlive the parent.
                if self.stop_event.is_set():
                    return
                time.sleep(min(delay, 1.0))
                continue
            self._post(payload)

    def _post(self, payload: dict) -> None:
        # Send, and on a 429 honor Discord's retry_after and try again (bounded)
        # rather than dropping the payload — the burst that trips Discord's
        # short-term bucket must never silently eat a marketing-thread message.
        for attempt in range(self.max_retries_429 + 1):
            try:
                resp = requests.post(self.url, json=payload, timeout=10)
            except Exception as exc:  # noqa: BLE001 — reporting must never break trading
                log.warning("discord: send failed: %s", exc)
                break
            if resp.status_code != 429:
                break
            if attempt >= self.max_retries_429:
                log.warning("discord: 429 after %d retries — message dropped",
                            attempt)
                break
            wait = min(self._retry_after_seconds(resp), self.max_retry_sleep)
            log.warning("discord: 429 from webhook — retrying in %.2fs "
                        "(attempt %d)", wait, attempt + 1)
            time.sleep(wait)
        with self._cv:
            self._sent_at.append(time.monotonic())

    @staticmethod
    def _retry_after_seconds(resp) -> float:
        """Seconds to wait after a 429, from Discord's JSON ``retry_after`` (its
        preferred signal), falling back to the ``Retry-After`` header, then 1s."""
        try:
            ra = (resp.json() or {}).get("retry_after")
            if ra is not None:
                return max(0.0, float(ra))
        except Exception:  # noqa: BLE001 — malformed body → fall back to header
            pass
        try:
            return max(0.0, float(resp.headers.get("Retry-After", 1.0)))
        except (TypeError, ValueError):
            return 1.0


class DiscordReporter:
    # Tests flip this off to drain queues deterministically (no daemon
    # threads); production always runs with background draining.
    _autostart = True

    # Event categories controlling what reaches Discord. QUIET by default now
    # that the dashboard owns the live prediction view; the noisy categories are
    # off and the genuinely-notification-worthy ones are on. Class-level
    # defaults double as documentation; __init__ overrides each from config.
    EMIT_PREDICTIONS = False
    EMIT_DISCOVERY = False
    EMIT_PRIORITIZATION = False
    EMIT_DATA_WISHLIST = False
    EMIT_PULSE = True
    EMIT_CAPABILITY = True
    EMIT_BETS = True
    EMIT_SETTLEMENTS = True
    EMIT_GUARDIAN = True
    EMIT_ERRORS = True
    EMIT_DAILY_SUMMARY = True
    EMIT_STARTUP = True
    EMIT_ROTATION = True

    def __init__(self, config) -> None:
        self.config = config
        self.enabled = cfg_get(config, "discord_enabled", False)
        # Load each emit gate from config.discord_* with the class defaults.
        self.EMIT_PREDICTIONS = cfg_get(config, "discord_emit_predictions", False)
        self.EMIT_DISCOVERY = cfg_get(config, "discord_emit_discovery", False)
        self.EMIT_PRIORITIZATION = cfg_get(config, "discord_emit_prioritization",
                                           False)
        self.EMIT_DATA_WISHLIST = cfg_get(config, "discord_emit_data_wishlist",
                                          False)
        self.EMIT_PULSE = cfg_get(config, "discord_emit_pulse", True)
        self.EMIT_CAPABILITY = cfg_get(config, "discord_emit_capability", True)
        self.EMIT_BETS = cfg_get(config, "discord_emit_bets", True)
        self.EMIT_SETTLEMENTS = cfg_get(config, "discord_emit_settlements", True)
        self.EMIT_GUARDIAN = cfg_get(config, "discord_emit_guardian", True)
        self.EMIT_ERRORS = cfg_get(config, "discord_emit_errors", True)
        self.EMIT_DAILY_SUMMARY = cfg_get(config, "discord_emit_daily_summary",
                                          True)
        self.EMIT_STARTUP = cfg_get(config, "discord_emit_startup", True)
        self.EMIT_ROTATION = cfg_get(config, "discord_emit_rotation", True)
        self.system_webhook = (cfg_get(config, "discord_system_webhook", "")
                               or cfg_get(config, "discord_webhook_url", ""))
        self.niche_webhooks: dict = dict(
            cfg_get(config, "discord_niche_webhooks", {}) or {})
        self.queue_max = cfg_get(config, "discord_queue_max_size", 50)
        # Space consecutive webhook sends so a full marketing thread (opener +
        # a dozen replies fired in one scan) never trips Discord's short-term
        # burst bucket and drops messages. ~0.6s keeps us comfortably under it.
        self.min_send_interval = cfg_get(config,
                                         "discord_min_send_interval_seconds", 0.6)
        # Niches whose channel is marketing-only (nothing but marketing packs may
        # post there) and whether system messages may fall back to a niche
        # channel when no system webhook is set (off → they drop instead).
        self.marketing_only_niches = set(
            cfg_get(config, "discord_marketing_only_niches", []) or [])
        self.system_fallback_to_niche = cfg_get(
            config, "discord_system_fallback_to_niche", False)
        self._clients: dict[str, _WebhookClient] = {}
        self._clients_lock = threading.Lock()
        # data_wishlist dedup: (niche, what) -> last posted epoch.
        self._wishlist_last: dict[tuple[str, str], float] = {}
        self._wishlist_lock = threading.Lock()
        # Curated prediction dedup: (niche, market_id) -> (direction, prob).
        self._last_prediction_post: dict[tuple[str, str], tuple[str, float]] = {}
        self._prediction_lock = threading.Lock()
        # One-time warning per niche missing its own webhook.
        self._webhook_warned: set[str] = set()
        # Sprint 6 noise control: suppress identical consecutive prioritization
        # embeds. niche -> (n_prioritized, n_total) last posted.
        self._last_prioritization: dict[str, tuple[int, int]] = {}
        if self.enabled and not (self.system_webhook or self.niche_webhooks):
            self.enabled = False

    def shutdown(self, timeout: float = 10.0) -> None:
        """Signal all webhook workers to drain their queues and exit.
        Safe to call multiple times. Returns when all workers have stopped or
        after `timeout` seconds, whichever is first."""
        if getattr(self, "_shutdown_called", False):
            return
        self._shutdown_called = True

        # Signal every per-webhook client to stop, waking its drain thread.
        with self._clients_lock:
            clients = list(self._clients.values())
        for client in clients:
            if hasattr(client, "stop_event"):
                client.stop_event.set()
            cv = getattr(client, "_cv", None)
            if cv is not None:
                with cv:
                    cv.notify_all()

        # Wait for each worker thread to actually exit.
        deadline = time.time() + timeout
        for client in clients:
            worker = getattr(client, "_thread", None)
            if worker and worker.is_alive():
                remaining = max(0.1, deadline - time.time())
                worker.join(timeout=remaining)
                if worker.is_alive():
                    log.warning("discord: webhook worker did not exit within "
                                "timeout")
        log.info("discord reporter shutdown complete (%d webhook workers)",
                 len(clients))

    # ------------------------------------------------------------ routing
    def _client(self, url: str) -> _WebhookClient:
        with self._clients_lock:
            client = self._clients.get(url)
            if client is None:
                client = _WebhookClient(
                    url, max_queue=self.queue_max, autostart=self._autostart,
                    min_send_interval=self.min_send_interval)
                self._clients[url] = client
            return client

    def send_to_niche(self, niche_name: str, embed: dict | None = None,
                      critical: bool = False,
                      priority: "MessagePriority | None" = None,
                      marketing: bool = False,
                      content: str | None = None) -> None:
        """Route to the niche's webhook, or fall back to the system webhook
        with a niche label. Never silently drops — except a marketing-only niche
        channel, which drops every non-``marketing`` message so nothing but the
        marketing packs can reach it.

        Sends an embed by default; when ``content`` is given it sends a PLAIN-TEXT
        message instead (no embed) — which is what a phone can actually copy
        cleanly (embeds aren't copyable on Discord mobile; a fenced code block in
        message content gets a copy button)."""
        if not self.enabled:
            return
        if niche_name in self.marketing_only_niches and not marketing:
            return                          # this channel is marketing-only
        url = self.niche_webhooks.get(niche_name, "")
        if not url:
            if niche_name not in self._webhook_warned:
                self._webhook_warned.add(niche_name)
                log.warning(
                    "discord: no webhook for niche %r — messages fall back to "
                    "the system channel (set DISCORD_WEBHOOK_%s in .env)",
                    niche_name, niche_name.upper())
            url = self.system_webhook
            if content is None and embed is not None:
                embed = dict(embed)
                embed["title"] = f"[{niche_name}] {embed.get('title', '')}"
        if not url:
            log.warning("discord: no webhook for niche %r and no system "
                        "webhook — message not sent", niche_name)
            return
        payload = ({"content": str(content)[:2000]} if content is not None
                   else {"embeds": [embed]})
        self._client(url).enqueue(payload, critical=critical, priority=priority)

    def send_to_system(self, embed: dict, critical: bool = False,
                       immediate: bool = False,
                       priority: "MessagePriority | None" = None) -> None:
        if not self.enabled:
            return
        url = self.system_webhook
        if not url and self.system_fallback_to_niche:
            url = next(iter(self.niche_webhooks.values()), "")
        if not url:
            log.info("discord: no system webhook set — system message dropped "
                     "(set DISCORD_SYSTEM_WEBHOOK to receive these): %s",
                     embed.get("title"))
            return
        client = self._client(url)
        payload = {"embeds": [embed]}
        if immediate:
            client.send_now(payload)
        else:
            client.enqueue(payload, critical=critical, priority=priority)

    # ------------------------------------------------------- embed helpers
    @staticmethod
    def _embed(title: str, fields: list[tuple[str, str, bool]], color: int,
               footer_niche: str = "system", description: str = "") -> dict:
        embed = {
            "title": str(title)[:256],
            "color": color,
            "fields": [
                {"name": str(name)[:256], "value": str(value)[:1024] or "—",
                 "inline": bool(inline)}
                for name, value, inline in fields
            ][:25],
            "footer": {"text": f"onus4 • {footer_niche} • {_footer_ts()}"},
        }
        if description:
            embed["description"] = str(description)[:4000]
        return embed

    @staticmethod
    def _reasoning_block(adj) -> str:
        """Structured AI reasoning for the embed: a one-line summary, any quant
        flags (prefixed with a warning), then the key_points bullets. Falls back
        to the legacy prose (reasoning_human / rationale) for older adjustments
        that have no structured fields."""
        key_points = list(getattr(adj, "key_points", ()) or ())
        if not key_points:
            return (getattr(adj, "reasoning_human", "")
                    or getattr(adj, "rationale", "") or "")
        lines: list[str] = []
        summary = getattr(adj, "summary", "")
        if summary:
            lines.append(f"**{summary}**")
        for f in (getattr(adj, "quant_flags", ()) or ()):
            lines.append(f"⚠ {f}")
        lines.extend(f"• {p}" for p in key_points)
        return "\n".join(lines)

    @staticmethod
    def _confidence_block(prediction) -> str | None:
        """Render the objective confidence breakdown (Sprint 7) as a monospace
        block. Returns None for legacy predictions with no components, so the
        embed simply omits the row rather than showing an empty box."""
        comps = getattr(prediction, "confidence_components", None) or {}
        if not comps:
            return None
        notes = comps.get("notes") or []
        feat_note = next((n for n in notes if n.startswith("missing required")
                          or n.startswith("no required")), "")
        cal_note = next((n for n in notes if "calibrat" in n
                         or "unproven" in n), "")

        def line(label: str, key: str, note: str) -> str:
            val = comps.get(key)
            val_s = f"{val:.2f}" if isinstance(val, (int, float)) else "—"
            return f"  {label:<13}{val_s}" + (f"  ({note})" if note else "")

        overall = comps.get("overall")
        head = (f"{overall:.2f} overall" if isinstance(overall, (int, float))
                else "—")
        lines = [
            f"Confidence:  {head}",
            line("features:", "feature_completeness", feat_note),
            line("calibration:", "calibration", cal_note),
            line("samples:", "sample_size_factor", ""),
        ]
        return "```\n" + "\n".join(lines) + "\n```"

    # The fee math block: the highest-fidelity element in the system's UI.
    # Rendered ONLY from the edge engine's attached breakdown so every number
    # is exactly what the EV gate computed (fees from fees.per_contract).
    @staticmethod
    def _fee_math_block(decision) -> str:
        detail = getattr(decision, "detail", {}) or {}
        fm = detail.get("fee_math")
        if not fm or not fm.get("chosen"):
            reason = getattr(decision, "reject_reason", "") or "no analysis"
            return f"```\nno executable quote analysis — {reason}\n```"

        chosen = fm["chosen"]
        side = chosen["side"].upper()
        cost = chosen["cost"]
        exec_kind = "MAKER" if chosen["is_maker"] else "TAKER"

        def fee_line(label: str, cand: dict | None, chosen_flag: bool) -> str:
            if cand is None:
                return f"{label:<13} n/a"
            # Recover the venue rate from the actual fee so the displayed
            # formula always multiplies back to the exact fee value.
            c = cand["cost"]
            base = c * (1.0 - c)
            rate = cand["fee"] / base if base > 0 else 0.0
            line = (f"{label:<13}−{cand['fee']:.4f}  "
                    f"({rate:.4f} × {c:.3f} × {1 - c:.3f})")
            if chosen_flag:
                line += "  ← chosen"
            elif cand.get("reason") == "coinflip_taker_trap":
                line += "  [refused: coinflip band]"
            return line

        same_side = [c for c in fm["candidates"] if c["side"] == chosen["side"]]
        maker = next((c for c in same_side if c["is_maker"]), None)
        taker = next((c for c in same_side if not c["is_maker"]), None)

        # Required-edge composition for the chosen execution.
        req_parts = [f"cushion {fm['cushion']:.4f}"]
        if chosen.get("in_band") and chosen["is_maker"] and fm.get("coinflip_extra"):
            req_parts.append(f"coinflip extra {fm['coinflip_extra']:.4f}")
        if not chosen["is_maker"] and fm.get("taker_extra"):
            req_parts.append(f"taker extra {fm['taker_extra']:.4f}")
        required = chosen.get("required")

        spread = fm.get("spread") or 0.0
        lines = [
            f"Model P(win): {chosen['win_prob']:.3f}   ({side} side)",
            f"Exec price:   {cost:.3f}   ({exec_kind}"
            + (" — rests on book)" if chosen["is_maker"] else " — crosses spread)"),
            f"Gross edge:  {chosen['gross_edge']:+.4f}  "
            f"(model {chosen['win_prob']:.3f} − cost {cost:.3f})",
            fee_line("Maker fee:", maker, chosen["is_maker"]),
            fee_line("Taker fee:", taker, not chosen["is_maker"]),
            f"Half-spread:  {spread / 2:.4f}  "
            f"(spread {spread:.3f} / 2 — paid via exec price)",
            _RULE,
            f"Net edge:    {chosen['net_edge']:+.4f}  (gross − "
            f"{exec_kind.lower()} fee)",
        ]
        if required is not None:
            lines.append(f"Required:     {required:.4f}  ({' + '.join(req_parts)})")
            if decision.accepted:
                lines.append(f"✅ BET — net {chosen['net_edge']:+.4f} "
                             f"≥ required {required:.4f}")
            else:
                lines.append(f"⛔ PASS — net {chosen['net_edge']:+.4f} "
                             f"< required {required:.4f} "
                             f"({decision.reject_reason})")
        else:
            lines.append(f"⛔ PASS — {chosen.get('reason') or decision.reject_reason}"
                         " (taker refused in 0.40–0.60 band)")
        return "```\n" + "\n".join(lines) + "\n```"

    # ============================================================ events
    def pulse(self, payload: dict) -> None:
        """System channel heartbeat — compact, phone-readable."""
        if not self.EMIT_PULSE:
            return
        self.send_to_system(pulse_card(payload),
                            priority=MessagePriority.LOW)

    def niche_scan_complete(self, niche: str, stats: dict) -> None:
        """Niche channel, after every scan. One compact embed."""
        if not cfg_get(self.config, "report_scan_summary", True):
            return
        rejections: dict = stats.get("rejections", {}) or {}
        passes = sum(rejections.values())
        top = max(rejections.items(), key=lambda kv: kv[1])[0] if rejections else "—"
        fields = [
            ("Markets", str(stats.get("markets", 0)), True),
            ("Predictions", str(stats.get("predictions", 0)), True),
            ("Bets", str(stats.get("orders", 0)), True),
            ("Passes", f"{passes} (top: {top})", True),
            ("Balance", f"${stats.get('balance', 0):.2f}", True),
            ("Niche exposure", f"${stats.get('niche_exposure', 0):.2f}", True),
        ]
        self.send_to_niche(niche, self._embed(
            f"🔍 {niche} scan complete", fields, INFO, footer_niche=niche),
            priority=MessagePriority.LOW)

    def _should_post_curated_prediction(self, niche: str, market_id: str,
                                        probability: float) -> bool:
        """Post only when direction flips or probability moves materially."""
        direction = "YES" if probability > 0.5 else "NO"
        min_delta = float(cfg_get(self.config, "discord_prediction_min_delta",
                                  0.05))
        key = (niche, market_id)
        with self._prediction_lock:
            last = self._last_prediction_post.get(key)
            if last is None:
                return True
            last_dir, last_prob = last
            if last_dir != direction:
                return True
            return abs(probability - last_prob) >= min_delta

    def _record_curated_prediction(self, niche: str, market_id: str,
                                   probability: float) -> None:
        with self._prediction_lock:
            self._last_prediction_post[(niche, market_id)] = (
                "YES" if probability > 0.5 else "NO", float(probability))

    def prediction_made(self, niche: str, prediction, market, decision,
                        labels=None) -> None:
        """Niche channel: curated, phone-friendly prediction card. Posts only
        when the call is new or materially changed (direction flip or prob
        delta >= discord_prediction_min_delta).

        ``labels`` is an optional OutcomeLabels (from ``niche.outcome_labels``)
        naming what YES/NO mean; the reporter stays niche-agnostic and only
        renders it."""
        market_id = getattr(market, "market_id", "?")
        final = getattr(prediction, "final_prob", None)
        quant = getattr(prediction, "quant_prob", None)
        if final is None:
            final = quant
        if not self.EMIT_PREDICTIONS:
            conf = getattr(prediction, "confidence", None)
            log.info("prediction(%s): %s quant=%s final=%s conf=%s "
                     "(suppressed from Discord)", niche, market_id,
                     f"{quant:.3f}" if isinstance(quant, (int, float)) else "—",
                     f"{final:.3f}" if isinstance(final, (int, float)) else "—",
                     f"{conf:.3f}" if isinstance(conf, (int, float)) else "—")
            return
        if not cfg_get(self.config, "report_all_predictions", True):
            return
        accepted = bool(getattr(decision, "accepted", False))
        if (not accepted
                and cfg_get(self.config, "skip_markets_without_quotes", True)
                and getattr(market, "mid", None) is None):
            return
        prob = float(final or 0.5)
        if not self._should_post_curated_prediction(niche, market_id, prob):
            log.debug("prediction(%s): %s unchanged — skipping Discord",
                      niche, market_id)
            return
        self._record_curated_prediction(niche, market_id, prob)
        self.send_to_niche(
            niche, prediction_card(niche, prediction, market, decision, labels),
            priority=(MessagePriority.CRITICAL if accepted
                      else MessagePriority.HIGH))

    def _decision_fields(self, decision) -> list[tuple[str, str, bool]]:
        fm = (getattr(decision, "detail", {}) or {}).get("fee_math") or {}
        chosen = fm.get("chosen") or {}
        kelly = cfg_get(self.config, "kelly_fraction", 0.25)
        if decision.accepted and decision.intent is not None:
            intent = decision.intent
            is_maker = bool(chosen.get("is_maker"))
            # Same number the fee math block shows (un-rounded), not the
            # 5-decimal ledger rounding — one embed, one net edge.
            net = chosen.get("net_edge", intent.expected_edge)
            limit = (f"{intent.limit_price:.2f} YES ({intent.side.value.upper()} "
                     "side, resting)" if intent.limit_price is not None
                     else "market (taker)")
            return [
                ("Decision",
                 f"✅ BET — net edge {net:+.4f}, "
                 f"{'MAKER' if is_maker else 'TAKER'} order", True),
                ("Stake",
                 f"${intent.stake_usd:.2f} ({kelly:.0%} Kelly, "
                 f"{intent.contracts} contracts"
                 + (f", capped by {intent.sizing.capped_by}"
                    if intent.sizing.capped_by else "") + ")", True),
                ("Limit price", limit, True),
            ]
        required = chosen.get("required")
        net = chosen.get("net_edge")
        if net is not None and required is not None:
            why = f"net edge {net:+.4f} < required {required:.4f}"
        else:
            why = decision.reject_reason
        prefer_maker = fm.get("prefer_maker", True)
        would_be = "MAKER" if chosen.get("is_maker") else "TAKER"
        return [
            ("Decision", f"⛔ PASS — {why}", True),
            ("Order type",
             f"Would be {would_be} (prefer_maker={str(prefer_maker).lower()})"
             if chosen else "—", True),
            ("Kelly stake", "n/a (no viable edge)", True),
        ]

    def bet_placed(self, niche: str, intent, order, prediction) -> None:
        """Niche channel: order accepted by the venue."""
        if not self.EMIT_BETS:
            log.info("bet_placed(%s): %s %s %s contracts (suppressed from "
                     "Discord)", niche, getattr(intent, "market_id", "?"),
                     getattr(getattr(intent, "side", None), "value", "?"),
                     getattr(intent, "contracts", "?"))
            return
        is_maker = intent.limit_price is not None
        fields = [
            ("Market", intent.market_id, True),
            ("Side", intent.side.value.upper(), True),
            ("Contracts", str(intent.contracts), True),
            ("Stake", f"${intent.stake_usd:.2f}", True),
            ("Order type", intent.order_type.value.upper()
             + (" (maker)" if is_maker else " (taker)"), True),
        ]
        if is_maker:
            fields.append(("Limit price", f"{intent.limit_price:.2f} YES", True))
            fields.append(("Fill estimate", self._maker_fill_estimate(), True))
        fields.append(("Net edge", f"{intent.expected_edge:+.4f}", True))
        self.send_to_niche(niche, self._embed(
            "💰 Bet placed", fields, GOOD, footer_niche=niche), critical=True)

    def _maker_fill_estimate(self) -> str:
        # Paper fill model: P(fill)/tick → expected ticks = 1/p, one tick per
        # scan. Honest for paper; live maker fills have no clean estimate.
        p = cfg_get(self.config, "paper_maker_fill_prob", 0.35)
        interval = cfg_get(self.config, "scan_interval_seconds", 300)
        if p <= 0:
            return "resting until filled/canceled"
        return f"~{(interval / p) / 60:.0f} min (paper model)"

    def fill(self, niche: str, fill, market_pnl: float | None = None) -> None:
        """Niche channel: an order (typically maker) filled."""
        if not self.EMIT_BETS:
            return
        fields = [
            ("Market", fill.market_id, True),
            ("Side", fill.side.value.upper(), True),
            ("Qty", str(fill.quantity), True),
            ("Price (YES-eq)", f"{fill.price:.2f}", True),
            ("Fee", f"${fill.fee:.2f}", True),
            ("Liquidity", "maker" if fill.is_maker else "taker", True),
            ("Market P&L", f"${market_pnl:+.2f}" if market_pnl is not None
             else "open (unsettled)", True),
        ]
        self.send_to_niche(niche, self._embed(
            "📥 Fill", fields, GOOD, footer_niche=niche), critical=True)

    def settlement(self, niche: str, market_id: str, outcome_yes: bool,
                   pnl: float, prediction_prob: float,
                   title: str = "", calibration: dict | None = None,
                   learning: dict | None = None,
                   decision: dict | None = None, labels=None,
                   bet_type: str | None = None) -> None:
        """Niche channel: compact resolution card with verdict.

        ``labels`` is an optional OutcomeLabels naming what the resolved YES/NO
        outcome means; ``bet_type`` is the optional human bet-type label so the
        card states what kind of bet settled. Rendering stays niche-agnostic."""
        if not self.EMIT_SETTLEMENTS:
            log.info("settlement(%s): %s outcome=%s pnl=%+.2f predicted=%.3f "
                     "(suppressed from Discord)", niche, market_id,
                     "YES" if outcome_yes else "NO", pnl, prediction_prob)
            return
        self.send_to_niche(
            niche,
            settlement_card(niche, market_id, outcome_yes, pnl, prediction_prob,
                            title=title, decision=decision, labels=labels,
                            bet_type=bet_type),
            critical=True)

    def ai_adjustment(self, niche: str, prediction, market) -> None:
        """Niche channel: AI actually moved the probability."""
        if not self.EMIT_PREDICTIONS:
            return
        adj = prediction.ai_adjustment
        if adj is None:
            return
        delta = adj.applied_prob - prediction.quant_prob
        fields = [
            ("Market", market.title, True),
            ("Quant prob", f"{prediction.quant_prob:.3f}", True),
            ("AI adjusted", f"{adj.applied_prob:.3f}", True),
            ("Delta", f"{delta:+.3f}"
             + (" (clamped)" if adj.clamped else ""), True),
            ("Confidence", f"{adj.confidence:.2f}", True),
            ("Sources queried", ", ".join(adj.sources_queried) or "none", True),
            ("Rationale", adj.rationale[:300] or "—", False),
        ]
        self.send_to_niche(niche, self._embed(
            "🤖 AI adjustment", fields, AI, footer_niche=niche), critical=True)

    def ai_human_action_required(self, niche: str, market_id: str,
                                 description: str) -> None:
        """SYSTEM channel: AI found an improvement that needs a human."""
        if not self.EMIT_ERRORS:
            log.info("human_action(%s): %s — %s (suppressed from Discord)",
                     niche, market_id, str(description)[:120])
            return
        fields = [
            ("Niche", niche, True),
            ("Market", market_id, True),
            ("What to do", description[:1000] or "—", False),
        ]
        self.send_to_system(self._embed(
            "⚠️ onus4 Suggestion — Human Action Required", fields, WARN,
            footer_niche=niche), priority=MessagePriority.HIGH)

    def capability_online(self, niche: str, capability: str,
                          n_markets: int) -> None:
        """SYSTEM channel: a capability the bot built itself just came online,
        triggering re-evaluation of the markets that were waiting on it
        (Sprint 7 §6)."""
        if not self.EMIT_CAPABILITY:
            return
        fields = [
            ("Capability", capability, True),
            ("Niche", niche, True),
            ("Re-evaluating",
             f"{n_markets} {niche} market(s) that previously had placeholder "
             f"data", False),
        ]
        self.send_to_system(self._embed(
            f"✅ New capability online — {capability}", fields, GOOD,
            footer_niche=niche), priority=MessagePriority.HIGH)

    def calibration_update(self, niche: str, report: dict) -> None:
        """Niche channel, after the daily feedback loop — the 'is it
        improving?' signal."""
        trend = {"improving": "📈 improving", "worsening": "📉 worsening",
                 "flat": "➡️ flat"}.get(report.get("brier_trend", ""), "—")

        def num(key, fmt="{:.4f}"):
            v = report.get(key)
            return fmt.format(v) if v is not None else "n/a"

        fields = [
            ("Settled n", str(report.get("n", 0)), True),
            ("Brier (quant)", num("quant_brier"), True),
            ("Brier (final)", num("final_brier"), True),
            ("Log loss (final)", num("final_log_loss"), True),
            ("ROI", num("roi", "{:+.1%}"), True),
            ("Total bets", str(report.get("total_bets", 0)), True),
            ("Win rate", num("win_rate", "{:.1%}"), True),
            ("AI helped/hurt", f"{report.get('ai_helped_count', 0)}/"
                               f"{report.get('ai_hurt_count', 0)}", True),
            ("Trend vs last report", trend, True),
            ("Realized P&L", f"${report.get('realized_pnl', 0):+.2f}", True),
        ]
        self.send_to_niche(niche, self._embed(
            f"📊 {niche} calibration update", fields, AI, footer_niche=niche),
            priority=MessagePriority.HIGH)

    # ------------------------------------------------------ discovery events
    def discovery_complete(self, niche: str, markets: list,
                           series_matched: list | None = None,
                           newly_classified: int = 0,
                           new_count: int = 0) -> None:
        """Niche channel. ONE summary per discovery pass (Sprint 5 — no
        per-market embeds): which series matched (with the method that matched
        them), how many markets are new, and the top markets by volume.

        Sprint 6: only fires when something changed — a pass that added no new
        markets (and classified no new series) logs a one-line "unchanged" to
        stdout instead of re-posting the same embed to Discord.

        Sprint 8 follow-up: discovery summaries no longer go to Discord by
        default — the dashboard surfaces the discovered universe, and the daily
        summary embed reports new-market counts."""
        if not self.EMIT_DISCOVERY:
            return
        if new_count == 0 and not newly_classified:
            log.info("discovery(%s): unchanged — %d markets, none new "
                     "(Discord embed suppressed)", niche, len(markets))
            return
        n = len(markets)
        n_series = len(series_matched or [])
        fields: list[tuple[str, str, bool]] = []
        if new_count:
            fields.append(("🆕 New this pass",
                           f"{new_count} new markets discovered", True))

        if series_matched:
            # Sort series by total volume, richest first.
            ordered = sorted(series_matched,
                             key=lambda s: getattr(s, "volume", 0), reverse=True)
            lines = []
            for s in ordered[:8]:
                method = getattr(s, "method", "?")
                conf = getattr(s, "confidence", None)
                tag = (f"{method} {conf:.2f}" if method == "llm"
                       and conf is not None else method)
                title = (getattr(s, "title", "") or s.series_ticker)[:40]
                lines.append(
                    f"• {s.series_ticker} ({tag}) — {title} — "
                    f"{len(getattr(s, 'markets', []))} mkts, "
                    f"{_money(getattr(s, 'volume', 0))}")
            fields.append(("Series matched (method)", "\n".join(lines), False))

        top = sorted(markets, key=lambda m: getattr(m, "volume", 0),
                     reverse=True)[:5]
        if top:
            top_lines = "\n".join(
                f"{i}. \"{m.title[:60]}\" — {_money(getattr(m, 'volume', 0))}, "
                f"YES {_cents(getattr(m, 'mid', None))}"
                for i, m in enumerate(top, 1))
            fields.append(("Top markets by volume", top_lines, False))

        interval = (cfg_get(self.config, "scan_interval_seconds", 300)
                    * cfg_get(self.config, "discovery_interval_scans", 6))
        fields.append(("Next discovery",
                       _rel_time(time.time() + interval), True))
        if newly_classified:
            fields.append(("🆕 Newly classified",
                           f"{newly_classified} series newly classified by LLM, "
                           "cached for future runs", True))

        title = f"🔍 {niche} discovery — {n} markets across {n_series} series"
        self.send_to_niche(niche, self._embed(title, fields, INFO,
                                              footer_niche=niche),
                           priority=MessagePriority.NORMAL)

    def prioritization_complete(self, niche: str, total: int,
                                prioritized: list) -> None:
        """Niche channel, after each prioritization pass. ONE embed: how many
        of the discovered markets made the prediction cut, with the top few
        listed and their one-line reasoning. Replaces the per-market flood.

        ``prioritized`` is a list of PrioritizedMarket (the top-N that will be
        predicted on).

        Sprint 6: kill the "0/N prioritized" spam — a zero-prioritization cycle
        posts nothing (unless ``report_zero_prioritization``), and an embed
        identical to the last one for this niche is suppressed too.

        Sprint 8 follow-up: prioritization summaries no longer go to Discord by
        default (the dashboard shows what's followed)."""
        if not self.EMIT_PRIORITIZATION:
            return
        n_pri = len(prioritized)
        if n_pri == 0 and not cfg_get(self.config,
                                      "report_zero_prioritization", False):
            return
        key = (n_pri, total)
        if self._last_prioritization.get(niche) == key:
            return
        self._last_prioritization[niche] = key
        fields = [("Prioritized this cycle",
                   f"{n_pri}/{total} markets", True)]
        lines = []
        for pm in prioritized[:5]:
            m = pm.market
            title = (getattr(m, "title", "") or getattr(m, "market_id", ""))[:55]
            lines.append(f"{pm.rank}. \"{title}\" — score {pm.score:.2f} "
                         f"({pm.reasoning})")
        if lines:
            fields.append(("Top prioritized", "\n".join(lines), False))
        self.send_to_niche(niche, self._embed(
            f"📋 {niche}: {n_pri}/{total} markets prioritized this cycle",
            fields, INFO, footer_niche=niche), priority=MessagePriority.NORMAL)

    def following_status(self, followed: dict, pending: list) -> None:
        """SYSTEM channel, once per day. What the bot is actively following and
        any data requests still pending.

        ``followed`` is ``{niche: [market dicts]}``; ``pending`` is a list of
        pending data-request rows."""
        parts = []
        for niche, markets in sorted(followed.items()):
            if markets:
                parts.append(f"{niche} ({len(markets)} markets)")
        following_str = ", ".join(parts) or "nothing yet"
        fields = [("👁️ Following", following_str, False)]
        if pending:
            pend_lines = "\n".join(
                f"• {p.get('data_source', '?')} — {p.get('description', '')[:80]}"
                for p in pending[:8])
            fields.append((f"Pending data requests ({len(pending)})",
                           pend_lines, False))
        self.send_to_system(self._embed(
            "👁️ onus4 — Following status", fields, INFO),
            priority=MessagePriority.LOW)

    def emit_daily_summary(self, day_stats: dict) -> None:
        """SYSTEM channel: one embed per day at midnight CT summarizing what the
        bot did. Replaces the hourly rollup as the activity-digest surface now
        that per-scan/per-prediction embeds are suppressed.

        ``day_stats`` keys (all optional):
          predictions  {niche: count}
          bets         {niche: count}
          settled      {niche: count} (markets settled today)
          calibration  {niche: get_recent_calibration() dict}
          ai_cost_usd  float (LLM spend this day)
          suggestions  list[str] (top AI suggestions — Sprint 9 hook)
        """
        if not self.EMIT_DAILY_SUMMARY:
            return
        preds = day_stats.get("predictions", {}) or {}
        bets = day_stats.get("bets", {}) or {}
        settled = day_stats.get("settled", {}) or {}
        calibration = day_stats.get("calibration", {}) or {}

        def _per_niche(d: dict) -> str:
            return ", ".join(f"{k}: {v}" for k, v in sorted(d.items())
                             if v) or "none"

        fields: list[tuple[str, str, bool]] = [
            ("Predictions made", _per_niche(preds), False),
            ("Bets placed", _per_niche(bets), True),
            ("AI cost (today)", f"${float(day_stats.get('ai_cost_usd', 0)):.2f}",
             True),
        ]
        if settled:
            fields.append(("Markets settled", _per_niche(settled), False))
        cal_lines = []
        for niche, cal in sorted(calibration.items()):
            if isinstance(cal, dict) and cal.get("brier") is not None:
                cal_lines.append(
                    f"{niche}: brier {cal['brier']:.3f} (n={cal.get('n', 0)}, "
                    f"hit {cal.get('hit_rate')})")
        if cal_lines:
            fields.append(("Calibration shift", "\n".join(cal_lines), False))
        suggestions = list(day_stats.get("suggestions") or ())
        if suggestions:
            fields.append(("Notable AI suggestions",
                           "\n".join(f"• {str(s)[:120]}"
                                     for s in suggestions[:3]), False))
        self.send_to_system(self._embed("📅 onus4 — Daily Summary", fields, INFO),
                            priority=MessagePriority.LOW)

    def emit_startup_audit(self, record) -> None:
        """SYSTEM channel: one embed summarizing the startup ritual (Sprint 11).
        Surfaces capability deltas, portfolio rotation, decisions committed, and
        — prominently — an exhausted-credits warning so the operator knows the
        moment the bot wakes up degraded."""
        if not self.EMIT_STARTUP:
            log.info("startup ritual complete in %.1fs — %s (suppressed from "
                     "Discord)", getattr(record, "duration_seconds", 0.0) or 0.0,
                     record.summary() if hasattr(record, "summary") else "")
            return
        step1 = getattr(record, "step_1_capabilities", {}) or {}
        step3 = getattr(record, "step_3_portfolio", {}) or {}
        step4 = getattr(record, "step_4_decisions", {}) or {}
        added = step1.get("deltas_added", []) or []
        removed = step1.get("deltas_removed", []) or []
        current = step1.get("current", {}) or {}
        credits = current.get("anthropic_credits_available") or {}
        color = INFO
        fields: list[tuple[str, str, bool]] = [
            ("Duration",
             f"{getattr(record, 'duration_seconds', 0.0) or 0.0:.1f}s", True),
            ("Mode", str(current.get("mode", "?")), True),
            ("Decisions committed",
             str(len(step4.get("decisions_made", []) or [])), True),
        ]
        if isinstance(credits, dict) and credits.get("status") == "exhausted":
            color = BAD
            fields.append((
                "🛑 Anthropic credits", "EXHAUSTED — predictions will run "
                "quant-only until credits are restored", False))
        if step1.get("summary"):
            fields.append(("Capability census", step1["summary"], False))
        if added:
            fields.append(("🆕 Gained",
                           "\n".join(f"• {d}" for d in added[:8]), False))
        if removed:
            color = WARN if color == INFO else color
            fields.append(("⚠️ Lost",
                           "\n".join(f"• {d}" for d in removed[:8]), False))
        unfollowed = step3.get("unfollowed", []) or []
        added_mkts = step3.get("added", []) or []
        if unfollowed or added_mkts:
            lines = [f"− {u.get('market_id')} ({u.get('reason', '')})"
                     for u in unfollowed[:5]]
            lines += [f"+ {a.get('market_id')} ({a.get('reason', '')})"
                      for a in added_mkts[:5]]
            fields.append(("Portfolio rotation", "\n".join(lines) or "—", False))
        skipped = step4.get("decisions_skipped", []) or []
        if skipped:
            fields.append(("Decisions skipped", str(len(skipped)), True))
        self.send_to_system(self._embed(
            "🌅 onus4 — Startup ritual complete", fields, color),
            priority=MessagePriority.HIGH)

    def portfolio_rotation(self, niche: str, rotation: dict) -> None:
        """NICHE channel: a mid-session displacement happened (Sprint 11 §C)."""
        if not self.EMIT_ROTATION or not rotation:
            return
        dropped_closes = _rel_time(_to_epoch(rotation.get("dropped_closes_at")))
        added_closes = _rel_time(_to_epoch(rotation.get("added_closes_at")))
        fields = [
            ("Dropped",
             f"{rotation.get('dropped_market_id', '—')}\n"
             f"(score {float(rotation.get('dropped_score', 0.0)):.2f}, "
             f"closes {dropped_closes})", False),
            ("Added",
             f"{rotation.get('added_market_id', '—')}\n"
             f"(score {float(rotation.get('added_score', 0.0)):.2f}, "
             f"closes {added_closes})", False),
        ]
        self.send_to_niche(niche, self._embed(
            f"🔄 Portfolio rotation ({niche})", fields, EDGE,
            footer_niche=niche), priority=MessagePriority.NORMAL)

    def data_wishlist(self, niche: str, item: dict, market_id: str = "",
                      prediction_time: float | None = None) -> None:
        """SYSTEM channel: the AI is asking for a new data source, in plain
        English with how to get it. Deduplicated by (niche, what) so the same
        ask doesn't repost more than once per the configured window.

        Sprint 8 follow-up: data-wishlist asks no longer go to Discord by default
        — they surface on the dashboard's AI page now."""
        what = str(item.get("what", "")).strip()
        if not what:
            return
        if not self.EMIT_DATA_WISHLIST:
            return
        window = cfg_get(self.config, "data_wishlist_dedup_seconds", 24 * 3600)
        key = (niche, what.lower())
        now = time.time()
        with self._wishlist_lock:
            last = self._wishlist_last.get(key, 0.0)
            if now - last < window:
                return
            self._wishlist_last[key] = now

        trigger = market_id or "—"
        if prediction_time:
            trigger += f", prediction at {_ts(prediction_time)}"
        fields = [
            ("What I need", what[:1024], False),
            ("Why it would help", str(item.get("why", ""))[:1024] or "—", False),
            ("Estimated value",
             str(item.get("estimated_value", ""))[:1024] or "—", False),
            ("How to get it",
             str(item.get("how_to_get", ""))[:1024] or "—", False),
            ("Triggered by", trigger[:256], False),
        ]
        self.send_to_system(self._embed(
            f"⚠️ AI suggests new data source — {niche}", fields, WARN,
            footer_niche=niche), priority=MessagePriority.HIGH)

    def niche_hourly_rollup(self, niche: str, rollup: dict) -> None:
        """Niche channel, hourly. Summarizes the last N scans so the per-scan
        card can stay silent (it was noise every 5 min)."""
        if not cfg_get(self.config, "report_hourly_rollup", True):
            return
        top = rollup.get("top_edge_market") or {}
        top_str = (f"\"{str(top.get('title', ''))[:50]}\" "
                   f"(edge {top.get('net_edge', 0):+.4f})"
                   if top else "—")
        fields = [
            ("Scans (last hour)", str(rollup.get("scans", 0)), True),
            ("Predictions", str(rollup.get("predictions", 0)), True),
            ("Bets placed", str(rollup.get("orders", 0)), True),
            ("Markets scanned", str(rollup.get("markets", 0)), True),
            ("Niche exposure", f"${rollup.get('niche_exposure', 0):.2f}", True),
            ("Balance", f"${rollup.get('balance', 0):.2f}", True),
            ("Top market by edge", top_str, False),
        ]
        bets = rollup.get("bets_in_flight") or []
        if bets:
            fields.append(("Bets in flight",
                           "\n".join(f"• {b}" for b in bets[:6]), False))
        self.send_to_niche(niche, self._embed(
            f"📋 {niche} — hourly rollup", fields, INFO, footer_niche=niche),
            priority=MessagePriority.LOW)

    def learning_stored(self, niche: str, learning: dict) -> None:
        """Niche channel. Posts when a new structured learning is extracted."""
        value = learning.get("value", {}) or {}
        summary = ", ".join(f"{k}={v}" for k, v in value.items())[:300]
        fields = [
            ("Type", learning.get("learning_type", "—"), True),
            ("Subject", learning.get("subject", "—"), True),
            ("Key", learning.get("key", "—"), True),
            ("Samples", str(learning.get("sample_size", 0)), True),
            ("Confidence", f"{learning.get('confidence', 0):.2f}", True),
            ("Value", summary or "—", False),
        ]
        self.send_to_niche(niche, self._embed(
            f"📚 {niche}: new learning — {learning.get('subject', '')}",
            fields, AI, footer_niche=niche), priority=MessagePriority.NORMAL)

    def guardian_event(self, event_type: str, detail: dict) -> None:
        """SYSTEM channel, synchronous — bypasses queue and rate limiter.
        Breaker trips, kill switch, loss caps, stale-data halts."""
        if not self.EMIT_GUARDIAN:
            log.warning("guardian(%s): %s (suppressed from Discord)",
                        event_type, detail)
            return
        fields = [("Event", event_type, True)]
        for k, v in list(detail.items())[:10]:
            fields.append((str(k), str(v)[:200], True))
        self.send_to_system(self._embed(
            f"🚨 Guardian — {event_type}", fields, BAD), immediate=True)

    # --------------------------------------------------------- LLM budget
    def llm_budget_warning(self, status: dict) -> None:
        """SYSTEM channel: crossed 80% of the daily LLM budget."""
        if not self.EMIT_ERRORS:
            return
        fields = [
            ("Spend today", f"${status.get('cost_today_usd', 0):.2f}", True),
            ("Daily budget", f"${status.get('daily_budget_usd', 0):.2f}", True),
            ("Calls today", str(status.get("calls_today", 0)), True),
        ]
        self.send_to_system(self._embed(
            "⚠️ LLM budget at 80%", fields, WARN), critical=True)

    def llm_budget_halted(self, status: dict) -> None:
        """SYSTEM channel: daily LLM budget reached — degrading to quant-only."""
        if not self.EMIT_ERRORS:
            return
        fields = [
            ("Spend today", f"${status.get('cost_today_usd', 0):.2f}", True),
            ("Daily budget", f"${status.get('daily_budget_usd', 0):.2f}", True),
            ("Calls today", str(status.get("calls_today", 0)), True),
        ]
        self.send_to_system(self._embed(
            "⚠️ LLM daily budget reached — running quant-only until the daily "
            "budget resets", fields, WARN), critical=True)
