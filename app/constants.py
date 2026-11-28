"""Domain constants, enums and the versioned competition policy.

Every rule value here is traceable to a source.  Where the official site does
not state something explicitly, the value is recorded as a *local assumption*
and must be reconfirmed by an operator against the official submission form
before any batch is sent.
"""

from __future__ import annotations

from enum import Enum

PROJECT_NAME = "JudolWatch Scanner"
PROJECT_VERSION = "0.1.0"


class CandidateStatus(str, Enum):
    """Internal processing status. Never conflated with an official verdict."""

    DISCOVERED = "DISCOVERED"
    INVALID = "INVALID"
    DUPLICATE = "DUPLICATE"
    QUEUED = "QUEUED"
    VERIFYING = "VERIFYING"
    VERIFIED = "VERIFIED"
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    UNREACHABLE = "UNREACHABLE"


#: Statuses that still require operator work.
ACTIONABLE_STATUSES = (
    CandidateStatus.DISCOVERED,
    CandidateStatus.QUEUED,
    CandidateStatus.VERIFYING,
    CandidateStatus.VERIFIED,
    CandidateStatus.PENDING_REVIEW,
)


class OfficialStatus(str, Enum):
    """Competition-side status, *only* ever set from recorded organizer output."""

    NOT_SUBMITTED = "NOT_SUBMITTED"
    PENDING = "PENDING"
    VALID = "VALID"
    DUPLICATE = "DUPLICATE"
    REJECTED = "REJECTED"


#: Only this official status yields a competition point.
SCORING_OFFICIAL_STATUS = OfficialStatus.VALID


class Category(str, Enum):
    ONLINE_GAMBLING = "ONLINE_GAMBLING"
    DIGITAL_FRAUD = "DIGITAL_FRAUD"
    PHISHING = "PHISHING"
    SUSPECTED_ILLEGAL_LENDING = "SUSPECTED_ILLEGAL_LENDING"
    OTHER_SUSPECTED_ILLEGAL_ACTIVITY = "OTHER_SUSPECTED_ILLEGAL_ACTIVITY"
    LEGITIMATE = "LEGITIMATE"
    PARKED_DOMAIN = "PARKED_DOMAIN"
    UNREACHABLE = "UNREACHABLE"
    UNKNOWN = "UNKNOWN"


#: Categories that may be considered when building a competition batch.
#: Membership here is NOT an approval; human approval is still required.
REPORTABLE_CATEGORIES = frozenset(
    {
        Category.ONLINE_GAMBLING,
        Category.DIGITAL_FRAUD,
        Category.PHISHING,
        Category.SUSPECTED_ILLEGAL_LENDING,
        Category.OTHER_SUSPECTED_ILLEGAL_ACTIVITY,
    }
)


class ReviewDecision(str, Enum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    RECHECK = "RECHECK"
    MARK_UNCERTAIN = "MARK_UNCERTAIN"


#: Review decision -> resulting candidate status.
REVIEW_STATUS_MAP = {
    ReviewDecision.APPROVE: CandidateStatus.APPROVED,
    ReviewDecision.REJECT: CandidateStatus.REJECTED,
    ReviewDecision.RECHECK: CandidateStatus.QUEUED,
    ReviewDecision.MARK_UNCERTAIN: CandidateStatus.PENDING_REVIEW,
}


class ClassificationLayer(str, Enum):
    RULE = "RULE"
    AI = "AI"


class VerificationStage(str, Enum):
    HTTP = "HTTP"
    BROWSER = "BROWSER"


class JobState(str, Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    DONE = "DONE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class JobKind(str, Enum):
    VERIFY = "VERIFY"
    BROWSER_VERIFY = "BROWSER_VERIFY"
    CLASSIFY = "CLASSIFY"


class EvidenceKind(str, Enum):
    METADATA = "METADATA"
    TEXT = "TEXT"
    SCREENSHOT = "SCREENSHOT"
    HTML = "HTML"


# ---------------------------------------------------------------------------
# Competition policy (versioned)
# ---------------------------------------------------------------------------

POLICY_VERSION = "2026-11-28.1"
POLICY_SOURCE = "https://imphnen.dev/hackaton-anti-judol/info"
POLICY_CHECKED_AT = "2026-11-28T05:35:00Z"

MAX_URL_LENGTH = 300
OFFICIAL_MAX_BATCH_SIZE = 20
OFFICIAL_BULK_INTERVAL_SECONDS = 3
COMPETITION_TIMEZONE = "Asia/Jakarta"

#: Submit window: inclusive start, exclusive end (WIB).
SUBMIT_WINDOW_START = "2026-12-05T00:00:00+07:00"
SUBMIT_WINDOW_END = "2026-12-06T00:00:00+07:00"
REGISTRATION_CLOSES = "2026-12-04T00:00:00+07:00"

#: What the operator types into the official form.
#:
#: "canonical"   -> the recorded form the official dedupe rules describe,
#:                  e.g. ``tokobudi.id/produk`` (matches the worked examples on
#:                  the official page).
#: "original"    -> the discovered absolute URL, e.g. ``https://tokobudi.id/produk``
#:                  (matches "berbentuk http atau https").
#:
#: The official page does not state which literal string the form accepts, so
#: this stays configurable and MUST be confirmed in the official form preview.
SUBMIT_FORM_STYLE_DEFAULT = "canonical"

#: Local defensive validation thresholds (documented assumptions, not official).
MIN_HOST_LABELS = 2
MAX_HOST_LENGTH = 253
MAX_LABEL_LENGTH = 63

ASSUMPTIONS = (
    "Official page does not state which literal string the submit form accepts; "
    "the recorded canonical form is used by default and must be confirmed in the "
    "official form preview.",
    "Official page does not state a bulk-submission count or delay on the public "
    "rules page (the figure is only visible in the FAQ widget); batch size 20 and "
    "3s spacing are treated as configurable policy, not verified facts.",
    "Trailing-dot hostnames are stripped (DNS-equivalent) as a local assumption.",
    "Non-ASCII hostnames are IDNA/punycode encoded as a local assumption; paths "
    "keep their original bytes and are never percent-decoded.",
)


CATEGORY_VALUES = tuple(c.value for c in Category)
