"""Opt-in interaction contracts. No scheduler, credentials, or persistence.

Verification records are supplied by trusted application code after account-level
checks, never inferred from the existence of an endpoint or from unit tests.
Callers retain the existing risk preflight, account lock and task journal.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Protocol, runtime_checkable


class CapabilityStatus(str, Enum):
    IMPLEMENTED = "implemented"          # code exists; not account-verified
    VERIFIED = "verified"
    NOT_IMPLEMENTED = "not_implemented"
    UNSUPPORTED = "unsupported"          # this transport cannot meet the contract
    RESTRICTED = "restricted"


class WriteState(str, Enum):
    NOT_SUBMITTED = "not_submitted"
    SUBMITTED = "submitted"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class CommentRef:
    platform: str
    work_id: str
    comment_id: str = ""
    parent_comment_id: str = ""
    root_comment_id: str = ""


@dataclass(frozen=True)
class UserRef:
    platform: str
    uid: str = ""
    sec_uid: str = ""
    display_id: str = ""
    profile_url: str = ""


@dataclass(frozen=True)
class CapabilityVerification:
    platform: str
    account_id: int
    operation: str
    transport: str
    evidence: str
    expires_at: datetime

    def matches(self, platform: str, account_id: int, operation: str,
                transport: str) -> bool:
        return (bool(self.evidence.strip()) and self.expires_at.tzinfo is not None
                and self.expires_at > datetime.now(timezone.utc)
                and (self.platform, self.account_id, self.operation, self.transport)
                == (platform, account_id, operation, transport))


@dataclass(frozen=True)
class PlatformCapability:
    platform: str
    operation: str
    transport: str
    status: CapabilityStatus
    source: str = ""
    reason: str = ""

    @property
    def enabled(self) -> bool:
        return self.status == CapabilityStatus.VERIFIED

    def for_account(self, account: Any, verifications=()) -> PlatformCapability:
        if account is None:
            return replace(self, reason=self.reason or "account_required_for_verification")
        if (getattr(account, "platform", None) != self.platform
                or not getattr(account, "id", None)):
            return replace(self, status=CapabilityStatus.RESTRICTED,
                           reason="account_platform_mismatch")
        if self.status == CapabilityStatus.IMPLEMENTED:
            if any(v.matches(self.platform, account.id, self.operation, self.transport)
                   for v in verifications):
                return replace(self, status=CapabilityStatus.VERIFIED, reason="")
            return replace(self, reason="account_capability_unverified")
        return self


@dataclass(frozen=True)
class WriteOutcome:
    state: WriteState
    platform: str
    operation: str
    transport: str
    result_id: str = ""
    reason: str = ""
    evidence: tuple[str, ...] = ()
    submission_state: str = "unknown"
    error_category: str = ""
    related_ids: tuple[tuple[str, str], ...] = ()

    def __post_init__(self):
        if self.submission_state not in {"unknown", "not_submitted", "submitted"}:
            raise ValueError("invalid submission_state")
        if self.submission_state == "unknown" and self.state != WriteState.UNCERTAIN:
            object.__setattr__(self, "submission_state",
                               "not_submitted" if self.state == WriteState.NOT_SUBMITTED else "submitted")
        if self.state == WriteState.NOT_SUBMITTED and self.submission_state != "not_submitted":
            raise ValueError("contradictory submission state")
        read_confirmed_conversation = (self.state == WriteState.CONFIRMED
                                       and self.operation == "dm.ensure_conversation"
                                       and self.submission_state == "not_submitted")
        if (self.state in {WriteState.SUBMITTED, WriteState.CONFIRMED, WriteState.REJECTED}
                and self.submission_state != "submitted" and not read_confirmed_conversation):
            raise ValueError("contradictory submission state")
        if self.reason and not self.error_category:
            object.__setattr__(self, "error_category", "business" if self.state == WriteState.REJECTED else
                               "unconfirmed" if self.state in {WriteState.SUBMITTED, WriteState.UNCERTAIN} else "validation")
        if not isinstance(self.state, WriteState):
            raise ValueError("state must be a WriteState")
        if self.state in {WriteState.SUBMITTED, WriteState.CONFIRMED, WriteState.REJECTED} and not self.evidence:
            raise ValueError("submission/confirmation/rejection requires evidence")

    @property
    def ok(self) -> bool:
        return self.state == WriteState.CONFIRMED

    @property
    def requires_reconciliation(self) -> bool:
        return self.state in {WriteState.SUBMITTED, WriteState.UNCERTAIN}

    @property
    def allows_fallback(self) -> bool:
        # This contract never authorizes a second write, including on rejection.
        return False


@dataclass(frozen=True)
class InteractionRequest:
    platform: str
    account_id: int
    operation: str
    transport: str
    comment: CommentRef | None = None
    user: UserRef | None = None
    text: str = ""
    conversation_id: str = ""
    conversation_short_id: str = ""
    ticket: str = field(default="", repr=False)
    xsec_token: str = field(default="", repr=False)


OPERATIONS = ("comments.read", "comments.reply_exact", "users.resolve",
              "dm.ensure_conversation", "dm.send_existing", "dm.send_first",
              "writes.reconcile")
WRITE_OPERATIONS = frozenset(OPERATIONS) - {"comments.read", "users.resolve", "writes.reconcile"}

# Evidence describes implementation only; NONE of these entries is verified.
_IMPLEMENTATIONS = {
    ("tiktok", "comments.read", "api"): "app/platforms/tiktok/reads.py:comments",
    ("tiktok", "comments.read", "browser"): "app/browser/tiktok_fetcher.py:fetch_tiktok_comments",
    ("douyin", "comments.read", "api"): "app/platforms/douyin/client.py:fetch_all_comments",
    ("douyin", "comments.read", "browser"): "app/browser/fetcher.py:fetch_comments",
    ("douyin", "comments.reply_exact", "browser"): "app/browser/fetcher.py:post_comment_browser(target_comment_id)",
    ("douyin", "comments.reply_exact", "api"): "app/platforms/douyin/client.py:post_comment(reply_comment_id)",
    ("douyin", "users.resolve", "api"): "app/platforms/douyin/client.py:resolve_user_identifier",
    ("douyin", "dm.ensure_conversation", "api"): "app/platforms/douyin/client.py:create_dm_conversation",
    ("douyin", "dm.send_existing", "api"): "app/platforms/douyin/client.py:send_dm",
    ("xhs", "comments.read", "api"): "app/platforms/xhs/client.py:collect_note_comments",
    ("xhs", "comments.read", "browser"): "app/browser/xhs_fetcher.py:fetch_xhs_comments",
    ("xhs", "comments.reply_exact", "api"): "app/platforms/xhs/client.py:post_comment(target_comment_id)",
    ("xhs", "comments.reply_exact", "browser"): "app/platforms/xhs/browser_writes.py:comment_xhs_browser(target_text='')",
    ("xhs", "users.resolve", "api"): "app/platforms/xhs/client.py:user_info",
    ("xhs", "dm.send_first", "browser"): "app/browser/interaction_dm.py:send_browser_dm",
    ("douyin", "dm.send_first", "browser"): "app/browser/interaction_dm.py:send_browser_dm",
    ("kuaishou", "comments.read", "browser"): "app/browser/ks_fetcher.py:fetch_ks_comments",
}
_LIMITATIONS = {
    ("kuaishou", "comments.reply_exact", "browser"): (CapabilityStatus.UNSUPPORTED, "Existing browser reply locates text, not exact comment ID"),
    ("shipinhao", "comments.reply_exact", "browser"): (CapabilityStatus.RESTRICTED, "Own-work assistant reply is not an exact-ID public-work contract"),
    ("shipinhao", "comments.read", "browser"): (CapabilityStatus.RESTRICTED, "app/browser/channels_fetcher.py:fetch_channels_comments; own works only"),
    ("xhs", "dm.send_existing", "browser"): (CapabilityStatus.RESTRICTED, "Profile-targeted send_dm does not accept an exact existing conversation ID"),
    ("douyin", "dm.send_existing", "browser"): (CapabilityStatus.RESTRICTED, "Profile-targeted send_dm does not accept an exact existing conversation ID"),
}


def capability(platform: str, operation: str, transport: str) -> PlatformCapability:
    if platform not in {"douyin", "xhs", "kuaishou", "shipinhao", "tiktok"} or operation not in OPERATIONS or transport not in {"api", "browser"}:
        return PlatformCapability(platform, operation, transport, CapabilityStatus.UNSUPPORTED,
                                  reason="unknown_platform_operation_or_transport")
    key = platform, operation, transport
    if key in _LIMITATIONS:
        status, reason = _LIMITATIONS[key]
        return PlatformCapability(*key, status, reason=reason)
    if key in _IMPLEMENTATIONS:
        return PlatformCapability(*key, CapabilityStatus.IMPLEMENTED, source=_IMPLEMENTATIONS[key])
    return PlatformCapability(*key, CapabilityStatus.NOT_IMPLEMENTED,
                              reason="No standalone implementation meeting this contract")


@runtime_checkable
class PlatformAdapter(Protocol):
    platform: str
    account_id: int

    async def execute(self, request: InteractionRequest) -> WriteOutcome: ...
    async def read(self, request: InteractionRequest) -> Any: ...


class AdapterRegistry:
    """Account-scoped registrations; no singleton clients or implicit fallback."""
    def __init__(self):
        self._adapters: dict[tuple[str, int], PlatformAdapter] = {}

    def register(self, adapter: PlatformAdapter) -> None:
        key = adapter.platform, adapter.account_id
        if key in self._adapters:
            raise ValueError("adapter already registered")
        self._adapters[key] = adapter

    def get(self, platform: str, account_id: int) -> PlatformAdapter:
        return self._adapters[(platform, account_id)]
