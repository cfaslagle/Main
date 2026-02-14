"""
Identity Tracker — Maps Signal UUIDs to usernames, phone numbers, and profile data.

Tracks identity changes over time so that even if a user changes their username
or profile name, the UUID-based identity chain is preserved.
"""

import json
import logging
from datetime import datetime, timezone
from dataclasses import dataclass, field, asdict

logger = logging.getLogger(__name__)


@dataclass
class IdentityRecord:
    """A single identity snapshot for a Signal user."""
    service_id: str  # UUID — the permanent, immutable identifier
    e164: str | None  # Phone number in E.164 format
    profile_name: str | None
    profile_family_name: str | None
    profile_full_name: str | None
    username: str | None
    group_ids: list[str] = field(default_factory=list)
    first_seen: str = ""
    last_seen: str = ""
    conversation_id: str = ""
    conversation_type: str = ""  # "private" or "group"


@dataclass
class IdentityChange:
    """Records a change in a user's identity attributes."""
    service_id: str
    timestamp: str
    field_changed: str
    old_value: str | None
    new_value: str | None


class IdentityTracker:
    """
    Builds and maintains a UUID-indexed identity database from Signal conversations.

    Key principle: The serviceId (UUID) is the PERMANENT identifier. Everything
    else (phone number, profile name, username) can change. This tracker records
    the full history of changes.
    """

    def __init__(self):
        # UUID -> current IdentityRecord
        self.identities: dict[str, IdentityRecord] = {}
        # UUID -> list of IdentityChange
        self.change_history: dict[str, list[IdentityChange]] = {}
        # Phone number -> UUID (reverse lookup)
        self.e164_to_uuid: dict[str, str] = {}
        # Conversation ID -> UUID
        self.conv_id_to_uuid: dict[str, str] = {}

    def process_conversations(self, conversations: list[dict]) -> None:
        """
        Process all conversations from the Signal database to build
        the identity map.
        """
        now = datetime.now(timezone.utc).isoformat()

        for conv in conversations:
            parsed = conv.get("_parsed", {})
            conv_type = conv.get("type", parsed.get("type", ""))

            if conv_type == "private":
                self._process_private_conversation(conv, parsed, now)
            elif conv_type == "group":
                self._process_group_conversation(conv, parsed, now)

    def _process_private_conversation(
        self, conv: dict, parsed: dict, timestamp: str
    ) -> None:
        """Extract identity from a private (1:1) conversation."""
        service_id = (
            conv.get("serviceId")
            or parsed.get("serviceId")
            or parsed.get("uuid")
        )
        if not service_id:
            return

        e164 = conv.get("e164") or parsed.get("e164")
        profile_name = conv.get("profileName") or parsed.get("profileName")
        profile_family = conv.get("profileFamilyName") or parsed.get("profileFamilyName")
        profile_full = conv.get("profileFullName") or parsed.get("profileFullName")
        username = parsed.get("username")
        conv_id = conv.get("id", "")

        self._update_identity(
            service_id=service_id,
            e164=e164,
            profile_name=profile_name,
            profile_family_name=profile_family,
            profile_full_name=profile_full,
            username=username,
            conversation_id=conv_id,
            conversation_type="private",
            timestamp=timestamp,
        )

    def _process_group_conversation(
        self, conv: dict, parsed: dict, timestamp: str
    ) -> None:
        """Extract member identities from a group conversation."""
        group_id = conv.get("groupId") or parsed.get("groupId", "")
        members_str = conv.get("members", "")
        member_uuids = []

        if members_str:
            member_uuids = members_str.strip().split(" ")

        # Also check parsed JSON for membersV2
        members_v2 = parsed.get("membersV2", [])
        for member in members_v2:
            aci = member.get("aci") or member.get("uuid")
            if aci and aci not in member_uuids:
                member_uuids.append(aci)

        for uuid in member_uuids:
            if not uuid:
                continue
            if uuid in self.identities:
                if group_id and group_id not in self.identities[uuid].group_ids:
                    self.identities[uuid].group_ids.append(group_id)
            else:
                self._update_identity(
                    service_id=uuid,
                    e164=None,
                    profile_name=None,
                    profile_family_name=None,
                    profile_full_name=None,
                    username=None,
                    conversation_id="",
                    conversation_type="group_member",
                    timestamp=timestamp,
                    group_id=group_id,
                )

    def _update_identity(
        self,
        service_id: str,
        e164: str | None,
        profile_name: str | None,
        profile_family_name: str | None,
        profile_full_name: str | None,
        username: str | None,
        conversation_id: str,
        conversation_type: str,
        timestamp: str,
        group_id: str = None,
    ) -> None:
        """Update or create an identity record, logging any changes."""
        existing = self.identities.get(service_id)

        if existing:
            # Track changes
            changes = []
            if e164 and e164 != existing.e164:
                changes.append(("e164", existing.e164, e164))
                existing.e164 = e164
            if profile_name and profile_name != existing.profile_name:
                changes.append(("profile_name", existing.profile_name, profile_name))
                existing.profile_name = profile_name
            if profile_family_name and profile_family_name != existing.profile_family_name:
                changes.append(("profile_family_name", existing.profile_family_name, profile_family_name))
                existing.profile_family_name = profile_family_name
            if profile_full_name and profile_full_name != existing.profile_full_name:
                changes.append(("profile_full_name", existing.profile_full_name, profile_full_name))
                existing.profile_full_name = profile_full_name
            if username and username != existing.username:
                changes.append(("username", existing.username, username))
                existing.username = username
            if group_id and group_id not in existing.group_ids:
                existing.group_ids.append(group_id)

            existing.last_seen = timestamp

            for field_name, old_val, new_val in changes:
                change = IdentityChange(
                    service_id=service_id,
                    timestamp=timestamp,
                    field_changed=field_name,
                    old_value=old_val,
                    new_value=new_val,
                )
                self.change_history.setdefault(service_id, []).append(change)
                logger.info(
                    f"Identity change for {service_id}: "
                    f"{field_name} '{old_val}' -> '{new_val}'"
                )
        else:
            # New identity
            record = IdentityRecord(
                service_id=service_id,
                e164=e164,
                profile_name=profile_name,
                profile_family_name=profile_family_name,
                profile_full_name=profile_full_name,
                username=username,
                group_ids=[group_id] if group_id else [],
                first_seen=timestamp,
                last_seen=timestamp,
                conversation_id=conversation_id,
                conversation_type=conversation_type,
            )
            self.identities[service_id] = record
            if e164:
                self.e164_to_uuid[e164] = service_id
            if conversation_id:
                self.conv_id_to_uuid[conversation_id] = service_id

    def enrich_messages(self, messages: list[dict]) -> list[dict]:
        """
        Add identity information to messages. Resolves sourceServiceId
        to full identity records and adds _sender_identity to each message.
        """
        for msg in messages:
            parsed = msg.get("_parsed", {})
            source_uuid = (
                msg.get("sourceServiceId")
                or parsed.get("sourceServiceId")
                or parsed.get("sourceUuid")
            )
            if source_uuid and source_uuid in self.identities:
                identity = self.identities[source_uuid]
                msg["_sender_identity"] = {
                    "uuid": identity.service_id,
                    "phone": identity.e164,
                    "name": identity.profile_full_name or identity.profile_name,
                    "username": identity.username,
                }
            else:
                # Try resolving by phone number
                source_e164 = msg.get("source") or parsed.get("source")
                if source_e164 and source_e164 in self.e164_to_uuid:
                    uuid = self.e164_to_uuid[source_e164]
                    identity = self.identities[uuid]
                    msg["_sender_identity"] = {
                        "uuid": identity.service_id,
                        "phone": identity.e164,
                        "name": identity.profile_full_name or identity.profile_name,
                        "username": identity.username,
                    }
                else:
                    msg["_sender_identity"] = {
                        "uuid": source_uuid,
                        "phone": msg.get("source"),
                        "name": None,
                        "username": None,
                    }
        return messages

    def lookup_by_uuid(self, uuid: str) -> IdentityRecord | None:
        return self.identities.get(uuid)

    def lookup_by_phone(self, e164: str) -> IdentityRecord | None:
        uuid = self.e164_to_uuid.get(e164)
        if uuid:
            return self.identities.get(uuid)
        return None

    def get_all_identities(self) -> list[dict]:
        """Get all identities as serializable dicts."""
        return [asdict(record) for record in self.identities.values()]

    def get_change_history(self, uuid: str = None) -> list[dict]:
        """Get identity change history, optionally filtered by UUID."""
        if uuid:
            changes = self.change_history.get(uuid, [])
            return [asdict(c) for c in changes]
        all_changes = []
        for changes in self.change_history.values():
            all_changes.extend(asdict(c) for c in changes)
        return sorted(all_changes, key=lambda c: c["timestamp"])

    def get_summary(self) -> dict:
        return {
            "total_identities": len(self.identities),
            "identities_with_phone": sum(
                1 for i in self.identities.values() if i.e164
            ),
            "identities_with_username": sum(
                1 for i in self.identities.values() if i.username
            ),
            "total_identity_changes": sum(
                len(changes) for changes in self.change_history.values()
            ),
        }
