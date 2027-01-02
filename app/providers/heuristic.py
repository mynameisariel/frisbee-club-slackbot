"""A deterministic draft provider: regexes plus dateparser, no LLM and no Slack calls.

Each step is a small pure function so it can be tested on its own. `HeuristicProvider`
just glues them together into a TaskDraft.
"""

import html
import re
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from dateparser.search import search_dates

from app.models import DEFAULT_EMOJI, CompletionRule, SourceMessage, TaskDraft
from app.providers.base import Directory

MAX_DESCRIPTION_CHARS = 3000  # Slack's limit for a modal plain-text input

# --- Mentions -------------------------------------------------------------------------

# Slack encodes mentions in message text like <@U123ABC> or <@U123ABC|bob>.
_USER_MENTION = re.compile(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>")
_GROUP_MENTION = re.compile(r"<!subteam\^([A-Z0-9]+)(?:\|[^>]*)?>")
_BROADCAST = re.compile(r"<!(?:channel|here|everyone)(?:\|[^>]*)?>")


@dataclass(frozen=True)
class Mentions:
    user_ids: tuple[str, ...] = ()
    group_ids: tuple[str, ...] = ()
    broadcast: bool = False  # @channel, @here or @everyone


def clean_description(text: str) -> str:
    # Slack sends message text with &, < and > escaped. Decode them so the modal shows
    # "Pay & sign" rather than "Pay &amp; sign" (&amp; last, so "&amp;lt;" stays "&lt;").
    text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    return text.strip()[:MAX_DESCRIPTION_CHARS]


def extract_mentions(text: str) -> Mentions:
    return Mentions(
        user_ids=_unique(_USER_MENTION.findall(text)),
        group_ids=_unique(_GROUP_MENTION.findall(text)),
        broadcast=bool(_BROADCAST.search(text)),
    )


def resolve_targets(
    mentions: Mentions, message: SourceMessage, directory: Directory
) -> tuple[tuple[str, ...], list[str]]:
    """Work out who must respond. Returns (user ids, notes for the admin)."""
    notes = []
    candidates = list(mentions.user_ids)

    groups_expanded = 0
    for group_id in mentions.group_ids:
        try:
            candidates.extend(directory.usergroup_member_ids(group_id))
            groups_expanded += 1
        except LookupError:
            note = "Couldn't expand a user group (user groups need a paid Slack plan)"
            if note not in notes:
                notes.append(note)

    no_mentions = not mentions.user_ids and not mentions.group_ids
    use_channel = no_mentions or mentions.broadcast
    if use_channel:
        candidates.extend(directory.channel_member_ids(message.channel_id))

    targets = tuple(
        user_id
        for user_id in _unique(candidates)
        if user_id != message.author_id and directory.is_human(user_id)
    )

    sources = []
    if use_channel:
        sources.append("all channel members")
    if mentions.user_ids:
        sources.append(_plural(len(mentions.user_ids), "mention"))
    if groups_expanded:
        sources.append(_plural(groups_expanded, "group"))
    notes.append(f"Targets: {' + '.join(sources)} ({_plural(len(targets), 'person', 'people')})")
    return targets, notes


# --- Deadline -------------------------------------------------------------------------

# Slack markup that would only confuse dateparser.
_SLACK_SPECIAL = re.compile(r"<[@#!][^>]*>")  # user/channel/group mentions, @here etc.
_SLACK_LINK = re.compile(r"<([^>|]*)(?:\|([^>]*))?>")  # <url> or <url|label>
_EMOJI_CODE = re.compile(r":[a-z0-9_+'-]+:")
# dateparser reads "$40" as the year 2040, "10%" as October and "+1" as a date.
_NUMBER_NOISE = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?|\d+(?:\.\d+)?\s?%|(?<!\w)\+\d+")
# dateparser treats "before" as part of a relative phrase and mangles
# "before Jan 20" into just "Jan", so we swap it for the equivalent "by".
_BEFORE = re.compile(r"\bbefore\b", re.IGNORECASE)

# A trigger word right before the candidate, optionally with filler like
# "due on the 20th" or "by end of next week".
_TRIGGER_BEFORE = re.compile(
    r"\b(?:by|due|before|deadline|until|till|no later than)\b[\s:,-]*"
    r"(?:(?:on|at|the|end|of|this)\s+)*$",
    re.IGNORECASE,
)
_TRIGGER_AT_START = re.compile(r"^(?:by|before|until|till)\b", re.IGNORECASE)

# Words that clearly name a day. Deliberately missing: "sat", "sun", "wed", "may",
# "mar", "march" and "today", which are also ordinary English words.
_DAY_WORDS = {
    *("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"),
    *("mon", "tue", "tues", "thu", "thur", "thurs", "fri"),
    *("january", "february", "april", "june", "july", "august"),
    *("september", "october", "november", "december"),
    *("jan", "feb", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec"),
    *("tomorrow", "tonight", "next", "day", "days", "week", "weeks", "weekend"),
    *("month", "months"),
}
_AMBIGUOUS_DAY_WORDS = {"sat", "sun", "wed", "may", "mar", "march", "today"}

_EXPLICIT_TIME = re.compile(
    r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)|\b\d{1,2}:\d{2}\b|\bnoon\b",
    re.IGNORECASE,
)
_MIDNIGHT = re.compile(r"\bmidnight\b", re.IGNORECASE)
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_DIGIT = re.compile(r"\d")

END_OF_DAY = time(23, 59)
# Anything further out than this is almost certainly a misparse.
MAX_DEADLINE_AHEAD = timedelta(days=366)


def find_deadline(text: str, now: datetime, tz: ZoneInfo) -> tuple[datetime | None, str | None]:
    """Find a deadline in the text. Returns (aware UTC datetime, matched phrase) or (None, None).

    A dateparser match only counts if it looks like a real date:
      - it names a day, month or relative day ("Friday", "Jan", "tomorrow", "next week"),
        has an explicit time ("7pm", "19:00", "noon") or is an ISO date (2027-01-12); or
      - it follows a trigger word ("by", "due", "before", "until", ...) and contains a
        digit or an ambiguous word ("due by the 15th", "by today", "before Sun").
    "now" never counts. Candidates after a trigger word win over the others.
    """
    search_text = _strip_markup_for_dates(text)
    now_local = now.astimezone(tz)
    settings = {
        "PREFER_DATES_FROM": "future",
        "TIMEZONE": tz.key,
        "RETURN_AS_TIMEZONE_AWARE": True,
        "RELATIVE_BASE": now_local.replace(tzinfo=None),
    }
    matches = search_dates(search_text, languages=["en"], settings=settings) or []

    first_plain = None
    search_from = 0
    for phrase, parsed in matches:
        position = search_text.find(phrase, search_from)
        if position >= 0:
            search_from = position + len(phrase)
        text_before = search_text[:position] if position >= 0 else ""
        after_trigger = bool(_TRIGGER_BEFORE.search(text_before) or _TRIGGER_AT_START.match(phrase))
        if not _looks_like_date(phrase, after_trigger):
            continue
        # Checked on plain dates first: "Dec 31 9999" would overflow when converted to UTC.
        if parsed.date() - now_local.date() > MAX_DEADLINE_AHEAD:
            continue
        deadline = _to_deadline(phrase, parsed, now_local, tz)
        if not now < deadline <= now + MAX_DEADLINE_AHEAD:
            continue
        if after_trigger:
            return deadline, phrase
        if first_plain is None:
            first_plain = (deadline, phrase)

    return first_plain or (None, None)


def _strip_markup_for_dates(text: str) -> str:
    text = _SLACK_SPECIAL.sub(" ", text)
    text = _SLACK_LINK.sub(lambda m: m.group(2) or " ", text)
    text = _EMOJI_CODE.sub(" ", text)
    text = html.unescape(text)  # Slack escapes &, < and > as &amp; &lt; &gt;
    text = _NUMBER_NOISE.sub(" ", text)
    return _BEFORE.sub("by", text)


def _looks_like_date(phrase: str, after_trigger: bool) -> bool:
    words = set(re.findall(r"[a-z]+", phrase.lower()))
    if words & _DAY_WORDS or _EXPLICIT_TIME.search(phrase) or _ISO_DATE.search(phrase):
        return True
    if after_trigger:
        return bool(words & _AMBIGUOUS_DAY_WORDS or _DIGIT.search(phrase) or "midnight" in words)
    return False


def _to_deadline(phrase: str, parsed: datetime, now_local: datetime, tz: ZoneInfo) -> datetime:
    """Turn dateparser's result into an aware UTC datetime.

    dateparser returns pytz-aware values, so we rebuild the local wall-clock time with
    zoneinfo. That gives the right UTC offset on either side of a DST change.
    """
    day = parsed.date()
    if _MIDNIGHT.search(phrase):
        # People mean the end of the named day. dateparser gives 00:00 at its start,
        # and for a bare "by midnight" the start of tomorrow, so use today then.
        if not _names_a_day(_MIDNIGHT.sub("", phrase)):
            day = now_local.date()
        wall_clock = END_OF_DAY
    elif _EXPLICIT_TIME.search(phrase):
        wall_clock = parsed.time()
    else:
        wall_clock = END_OF_DAY
    return datetime.combine(day, wall_clock, tzinfo=tz).astimezone(UTC)


def _names_a_day(phrase: str) -> bool:
    words = set(re.findall(r"[a-z]+", phrase.lower()))
    return bool(words & (_DAY_WORDS | _AMBIGUOUS_DAY_WORDS) or _DIGIT.search(phrase))


# --- Completion rule ------------------------------------------------------------------

# Emoji codes like :white_check_mark: (not preceded by a digit, so "7:30:" isn't one),
# or the unicode emoji Slack users type directly.
_EMOJI = re.compile(r"(?<!\d):([a-z0-9_+'-]+):|(\u2705|\u2714\ufe0f?|\U0001f44d)")
_UNICODE_EMOJI_NAMES = {
    "\u2705": "white_check_mark",  # ✅
    "\u2714": "heavy_check_mark",  # ✔
    "\u2714\ufe0f": "heavy_check_mark",  # ✔️
    "\U0001f44d": "+1",  # 👍
}
_REACT_WORD = re.compile(r"\breact\w*", re.IGNORECASE)
_ANY_REACTION = re.compile(r"react with any|any reaction|any emoji", re.IGNORECASE)
REACT_WINDOW_CHARS = 40


def find_completion_rule(text: str) -> CompletionRule:
    react_ends = [m.end() for m in _REACT_WORD.finditer(text)]
    for match in _EMOJI.finditer(text):
        name = match.group(1) or _UNICODE_EMOJI_NAMES[match.group(2)]
        if name.startswith("skin-tone-"):  # ":+1::skin-tone-2:" is just "+1"
            continue
        if any(0 <= match.start() - end <= REACT_WINDOW_CHARS for end in react_ends):
            return CompletionRule.only(name)
    if _ANY_REACTION.search(text):
        return CompletionRule.any_reaction()
    return CompletionRule.only(DEFAULT_EMOJI)


# --- Template -------------------------------------------------------------------------

_PAYMENT = re.compile(
    r"\$|\b(?:pay|pays|paying|paid|payment|payments|e-?transfer|fee|fees|dues|interac)\b",
    re.IGNORECASE,
)


def guess_template(text: str) -> str:
    return "payment" if _PAYMENT.search(text) else "waiver"


# --- Provider -------------------------------------------------------------------------


class HeuristicProvider:
    """Builds a TaskDraft from regexes and dateparser. Satisfies DraftProvider."""

    def __init__(self, tz: ZoneInfo):
        self.tz = tz

    def draft(self, message: SourceMessage, directory: Directory, now: datetime) -> TaskDraft:
        targets, notes = resolve_targets(extract_mentions(message.text), message, directory)
        deadline, phrase = find_deadline(message.text, now, self.tz)
        notes.append(f"Deadline from '{phrase}'" if phrase else "No deadline found")
        return TaskDraft(
            description=clean_description(message.text),
            deadline_utc=deadline,
            target_user_ids=targets,
            completion_rule=find_completion_rule(message.text),
            template=guess_template(message.text),
            notes=tuple(notes),
        )


# --- Small helpers --------------------------------------------------------------------


def _unique(items: list[str]) -> tuple[str, ...]:
    """Drop duplicates, keeping the first-seen order."""
    return tuple(dict.fromkeys(items))


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    word = singular if count == 1 else (plural or singular + "s")
    return f"{count} {word}"
