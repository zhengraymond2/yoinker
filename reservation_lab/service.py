"""Application operations shared by the HTTP process and durable worker.

No model participates in watch polling, email delivery or reply persistence.
"""
from __future__ import annotations

import uuid

from .domain import clean_text, validate_client, validate_watch
from .provider import FakeReservationClient


TABLES = ('watches', 'offers', 'clients', 'conversations', 'messages', 'attempts', 'traces', 'episodes')
RECOVERABLE = {'budget_exhausted', 'model_error', 'model_unconfigured', 'stopped'}


def new_id():
    return uuid.uuid4().hex


class Service:
    """Mutate application state using a Store and a ReservationClient provider."""

    def __init__(self, store, provider=None):
        self.store = store
        self.provider = provider if provider is not None else FakeReservationClient(store)

    def create_watch(self, data: dict) -> dict:
        """Create a validated watch and independent client record atomically.

        ``data`` follows domain.validate_watch: location, ISO start/end dates,
        group_size (1..20), vehicle_type, vehicle_length (0..60), optional
        preferences and client details. Unknown and malformed values are rejected.
        """
        validated = validate_watch(data)
        client = {'id': new_id(), 'version': 1, 'details': validated.pop('client', {})}
        for field in ('group_size', 'vehicle_type', 'vehicle_length'):
            client['details'][field] = validated[field]
        watch = dict(validated, id=new_id(), client_id=client['id'], state='active', created_at=self.store.clock())
        with self.store.transaction() as conn:
            self.store.put('clients', client, conn)
            self.store.put('watches', watch, conn)
        return watch

    def _queue_message(self, conn, conversation_id, body, key):
        # Stable key also protects message insertion on repeated worker delivery.
        for existing in self.store.list('messages', conn):
            if existing.get('dedupe_key') == key:
                return existing
        message = {'id': new_id(), 'conversation_id': conversation_id, 'direction': 'outbound',
                   'body': body, 'status': 'queued', 'created_at': self.store.clock(), 'dedupe_key': key}
        self.store.put('messages', message, conn)
        self.store.enqueue('deliver_message', {'message_id': message['id']}, 'deliver:'+key, conn)
        return message

    def poll(self) -> int:
        """Find matching openings using ordinary code; queue one notice per watch/offer.

        Returns the number of new conversations. This never starts an agent or
        implies email delivery. Provider searches run outside SQLite transactions.
        """
        count = 0
        for watch in self.store.list('watches'):
            if watch['state'] != 'active':
                continue
            client = self.store.get('clients', watch['client_id'])
            query = dict(watch, **client['details'])
            for offer in self.provider.search(query):
                with self.store.transaction() as conn:
                    current = self.store.get('watches', watch['id'], conn)
                    if current['state'] != 'active':
                        break
                    if any(c['watch_id'] == watch['id'] and c['offer_id'] == offer['id']
                           for c in self.store.list('conversations', conn)):
                        continue
                    safe_offer = {k:v for k,v in offer.items() if k not in {'scenario', 'lookups', 'lookup_count'}}
                    self.store.put('offers', safe_offer, conn)
                    conversation = {'id': new_id(), 'watch_id': watch['id'], 'offer_id': offer['id'],
                                    'client_id': watch['client_id'], 'state': 'notified',
                                    'authorization': None, 'created_at': self.store.clock()}
                    self.store.put('conversations', conversation, conn)
                    self._queue_message(conn, conversation['id'],
                        f"Opening {offer['id']} at {watch['location']}, {watch['start_date']} to {watch['end_date']}. "
                        'Reply here and explicitly select this offer to authorize a simulated booking. No booking has been made.',
                        'opening:'+watch['id']+':'+offer['id'])
                    count += 1
        return count

    def deliver(self, message_id: str) -> None:
        """Deliver a queued simulated outbound message; repeated calls are harmless."""
        message_id = clean_text(message_id, 'message_id', 128)
        with self.store.transaction() as conn:
            message = self.store.get('messages', message_id, conn)
            if not message or message['direction'] != 'outbound':
                raise ValueError('Unknown outbound message')
            if message['status'] == 'queued':
                message.update(status='delivered', delivered_at=self.store.clock())
                self.store.put('messages', message, conn)

    def reply(self, conversation_id: str, text: str, client_updates=None,
              authorize: bool = False, offer_id: str | None = None) -> dict:
        """Persist an inbox reply, validated client edits and one episode event.

        ``text`` is nonempty text, at most 5000 characters. ``client_updates`` is
        a partial validate_client dictionary, never raw payment data. Booking
        authorization requires ``authorize=True`` and this conversation's exact
        ``offer_id``. Plain “book it” cannot grant authorization. Updated details
        invalidate earlier version-specific authorization unless renewed here.
        Every actionable reply requires explicit authorization renewal: an unchecked
        authorize flag revokes prior authorization even when details are unchanged.
        At least one outbound message in the conversation must be delivered.
        After confirmed/uncertain submission, follow-up text is accepted read-only:
        edits and authorization are ignored and flagged in the event payload.
        """
        conversation_id = clean_text(conversation_id, 'conversation_id', 128)
        text = clean_text(text, 'text', 5000)
        if not text:
            raise ValueError('text must not be empty')
        if not isinstance(authorize, bool):
            raise ValueError('authorize must be a boolean')
        if client_updates is not None and not isinstance(client_updates, dict):
            raise ValueError('client_updates must be an object')
        updates = validate_client(client_updates or {}, partial=True)
        with self.store.transaction() as conn:
            conversation = self.store.get('conversations', conversation_id, conn)
            if not conversation:
                raise ValueError('Unknown conversation')
            watch = self.store.get('watches', conversation['watch_id'], conn)
            read_only = watch['state'] in {'confirmed', 'outcome_unknown', 'booking'}
            if not any(m['conversation_id'] == conversation_id and m['direction'] == 'outbound'
                       and m['status'] == 'delivered' for m in self.store.list('messages', conn)):
                raise ValueError('A queued notification must be delivered before receiving a reply')
            if authorize and offer_id != conversation['offer_id']:
                raise ValueError('Authorization must select this conversation\'s exact offer_id')
            client = self.store.get('clients', conversation['client_id'], conn)
            details = dict(client['details'], **updates)
            if not read_only and details != client['details']:
                client.update(details=details, version=client['version']+1)
                self.store.put('clients', client, conn)
                conversation['authorization'] = None
            if not read_only:
                conversation['authorization'] = None
            if authorize and not read_only:
                conversation['authorization'] = {'offer_id': offer_id, 'client_version': client['version']}
            message = {'id': new_id(), 'conversation_id': conversation_id, 'direction': 'inbound',
                       'body': text, 'status': 'received', 'created_at': self.store.clock(),
                       'read_only': read_only, 'ignored_changes': read_only and bool(updates or authorize)}
            self.store.put('messages', message, conn)
            conversation['inbound_revision'] = conversation.get('inbound_revision', 0) + 1
            conversation['latest_inbound_id'] = message['id']
            if not read_only:
                conversation['state'] = 'queued'
            self.store.put('conversations', conversation, conn)
            return self.store.event('agent_episode', {'conversation_id': conversation_id, 'message_id': message['id'],
                                     'read_only':read_only, 'ignored_changes':read_only and bool(updates or authorize)},
                                    'reply:'+message['id'], conn)

    def resume(self, conversation_id: str) -> dict:
        """Explicitly queue a fresh budget for a recoverable conversation.

        Unknown booking outcomes cannot resume: they require manual provider
        reconciliation, because another submission could create a duplicate.
        """
        with self.store.transaction() as conn:
            conversation = self.store.get('conversations', conversation_id, conn)
            if not conversation or conversation['state'] not in RECOVERABLE:
                raise ValueError('Conversation is not safely resumable')
            conversation['state'] = 'queued'
            self.store.put('conversations', conversation, conn)
            return self.store.event('agent_episode', {'conversation_id': conversation_id}, 'resume:'+new_id(), conn)

    def snapshot(self) -> dict:
        """Return JSON state for local inspection, including separate provider truth."""
        result = {table:self.store.list(table) for table in TABLES}
        result.update(jobs=self.store.jobs(), events=self.store.events(),
                      inventory=self.provider.inventory() if callable(getattr(self.provider,'inventory',None)) else [],
                      provider_bookings=self.provider.bookings() if callable(getattr(self.provider,'bookings',None)) else [])
        return result

    def reset(self) -> None:
        """Clear all simulated app/provider state. Stop the worker before resetting."""
        self.store.reset()
