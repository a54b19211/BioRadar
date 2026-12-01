"""No contact details on the data-holdings page (M56 ruling): a person's name, phone number or mailbox that a
record carries (the applicant's contact in a trial registry entry, "联系人：…" in a notice) is taken out of
every piece of record text this page shows -- the sample's opening text, the cells of the table window and
the full text of a cell. The stored record is not touched; only what is shown.

Four passes, in this order: a line that starts with a contact label (the whole line goes: label and
value), a contact label in the middle of a line (the label and its value go), any mailbox or phone number
left anywhere, then a contact label left alone at the very end (the text was cut right after it: no value
to take out, the bare label goes)."""

import re

_LABEL = (
    r"(?:申请人|联系|咨询|办公|固定|通讯)?"
    r"(?:联系人|联系方式|联系电话|电话|座机|固话|手机号?|传真|(?:电子)?邮箱|电子邮件|邮件|E-?mail|Contact|Phone|Tel|Fax)"
    r"(?:姓名|号码|信息)?"
)
_LABELS = rf"(?:{_LABEL}的?)+"
_COLON = r"\s*\**\s*[:：]"
_LINE = re.compile(rf"^[ \t>#*\-]*\**[^\n:：。，；]{{0,12}}?{_LABELS}\**{_COLON}[^\n]*\n?", re.M | re.I)
_INLINE = re.compile(rf"{_LABELS}\**{_COLON}\s*[^\s，。；;、]*", re.I)
# a label alone on the last line, cut right after it (no colon, or a colon and nothing): the 500-character cut of
# the sample's opening text can fall there, and the line passes above need a value after the colon
_TAIL = re.compile(rf"(?:^|\n)[ \t>#*\-]*\**{_LABELS}\**\s*[:：]?\s*\Z", re.I)
_MAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<![\d-])(?:\+?86[- ]?)?(?:1[3-9]\d{9}|0\d{2,3}[- ]?\d{7,8}(?:-\d{1,6})?)(?![\d])")


def strip_contacts(text: str | None) -> str:
    """text without any contact line, labelled contact or mailbox / phone number; anything else as it was."""
    if not text:
        return text or ""
    out = _LINE.sub("", text)
    out = _INLINE.sub("", out)
    out = _MAIL.sub("", out)
    out = _PHONE.sub("", out)
    return _TAIL.sub("", out)
