"""One simulated provider implementing the common reservation contract.

The provider ledger is deliberately distinct from application attempts and
beliefs. Public search/lookup responses omit scenario controls. ``inventory``
and ``bookings`` are administrative inspection methods, never agent tools.
"""
import hashlib
import json
from typing import Protocol, runtime_checkable
import uuid

from .domain import clean_text, validate_client, validate_offer


@runtime_checkable
class ReservationClient(Protocol):
    """Contract for fake or future real reservation integrations.

    A provider owns availability/compatibility rules and required field names.
    Booking must revalidate and use a durable idempotency key. A lost response
    must return outcome_unknown unless authoritative confirmation is available.
    """
    def search(self, watch: dict) -> list[dict]: ...
    def lookup_availability(self, offer_id: str, client: dict) -> dict: ...
    def make_booking(self, offer_id: str, client: dict, idempotency_key: str) -> dict: ...


class FakeReservationClient:
    """Persist simulated inventory/submissions in the supplied ``Store``.

    No network calls, email or purchases occur. Synthetic payment references
    are the only accepted payment input. The injected Store clock drives expiry.
    """
    def __init__(self, store):
        self.store = store

    def expose(self, data: dict) -> dict:
        """Create an opening from ``validate_offer`` input; return its admin record.

        Scenarios: success; unavailable; incompatible (forced vendor rejection);
        missing_information (adds arrival_time); payment_failed; disappears
        (first successful lookup consumes availability); technical_error (known
        unsuccessful); response_lost (provider books but returns uncertainty).
        """
        offer = validate_offer(data)
        offer.update(id=uuid.uuid4().hex, active=True, created_at=self.store.clock())
        with self.store.transaction() as conn:
            self.store.put('provider_offers', offer, conn)
            self.store.log('opening_created', 'Opening created',
                {'offer_id':offer['id'], 'location':offer['location'],
                 'start_date':offer['start_date'], 'end_date':offer['end_date']},
                conn=conn, key='opening-created:'+offer['id'])
        return offer

    def remove(self, offer_id: str):
        """Disable an opening by its nonempty offer id (text, <=128 characters).

        Unknown ids, invalid types and control characters raise ValueError.
        """
        offer_id = self._offer_id(offer_id)
        with self.store.transaction() as conn:
            offer = self.store.get('provider_offers', offer_id, conn)
            if offer is None:
                raise ValueError('unknown offer')
            offer['active'] = False
            self.store.put('provider_offers', offer, conn)
            self.store.log('opening_removed', 'Opening removed', {'offer_id':offer_id},
                conn=conn, key='opening-removed:'+offer_id)

    def inventory(self) -> list[dict]:
        """Return administrative inventory including private simulation controls."""
        return self.store.list('provider_offers')

    def bookings(self) -> list[dict]:
        """Return actual provider bookings for inspection/grading, not agent context."""
        return self.store.list('provider_bookings')

    @staticmethod
    def _offer_id(value):
        if isinstance(value, str) and any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError('offer_id must not contain control characters')
        value = clean_text(value, 'offer_id', 128)
        if not value:
            raise ValueError('offer_id is required')
        return value

    @staticmethod
    def _public(offer):
        return {key:value for key,value in offer.items() if key not in {'scenario', 'created_at'}}

    def search(self, watch: dict) -> list[dict]:
        """Return active unexpired openings covering the watch's full stay.

        ``watch`` supplies location and ISO start_date/end_date strings. A match
        requires opening.start_date <= watch.start_date and
        watch.end_date <= opening.end_date; equal boundaries are allowed.
        The opening is an availability window, not a request to extend the stay.
        Known group and vehicle compatibility constraints filter search results;
        lookup and booking
        authoritatively revalidate the selected offer.
        Search never triggers scenario side effects or reveals scenario names.
        """
        required = ('location', 'start_date', 'end_date')
        if not isinstance(watch, dict) or any(not isinstance(watch.get(key), str) for key in required):
            raise ValueError('search requires location and ISO start/end dates')
        known = validate_client({key:watch[key] for key in ('group_size', 'vehicle_type', 'vehicle_length') if key in watch})
        watch = validate_offer({key:watch[key] for key in required})
        result = []
        for offer in self.inventory():
            if known.get('group_size', 1) > offer['max_group_size'] or ('vehicle_type' in known and known['vehicle_type'] not in offer['vehicle_types']) or known.get('vehicle_length', 0) > offer['max_vehicle_length']:
                continue
            if (offer['active'] and offer['expires_at'] > self.store.clock()
                    and offer['scenario'] != 'unavailable'
                    and offer['location'].casefold() == watch['location'].strip().casefold()
                    and offer['start_date'] <= watch['start_date']
                    and watch['end_date'] <= offer['end_date']):
                result.append(self._public(offer))
        return result

    def _availability(self, offer, offer_id, client):
        if offer is None:
            return dict(offer_id=offer_id, available=False, compatible=False, required_fields=[], missing_fields=[], reason_code='offer_not_found', constraints={})
        required = list(dict.fromkeys(offer['required_fields'] + ['group_size', 'vehicle_type', 'vehicle_length']))
        missing = [key for key in required if client.get(key) is None or client.get(key) == '']
        constraints = {key:offer[key] for key in ('max_group_size', 'vehicle_types', 'max_vehicle_length', 'expires_at')}
        available = offer['active'] and offer['expires_at'] > self.store.clock() and offer['scenario'] != 'unavailable'
        compatible = True
        reason = 'available'
        if not available:
            reason = 'offer_expired' if offer['expires_at'] <= self.store.clock() else 'offer_unavailable'
        if 'group_size' in client and client['group_size'] > offer['max_group_size']:
            compatible, reason = False, 'group_size_exceeded'
        elif 'vehicle_type' in client and client['vehicle_type'] not in offer['vehicle_types']:
            compatible, reason = False, 'vehicle_type_incompatible'
        elif 'vehicle_length' in client and client['vehicle_length'] > offer['max_vehicle_length']:
            compatible, reason = False, 'vehicle_length_exceeded'
        elif offer['scenario'] == 'incompatible':
            compatible, reason = False, 'vendor_incompatible'
        elif available and missing:
            reason = 'required_information_missing'
        return dict(offer_id=offer_id, available=bool(available), compatible=compatible, required_fields=required, missing_fields=missing, reason_code=reason, constraints=constraints)

    def lookup_availability(self, offer_id: str, client: dict) -> dict:
        """Return current availability, compatibility and vendor-required fields.

        ``offer_id`` is nonempty text <=128 characters without controls and
        identifies a selected provider opening. ``client`` contains
        only validated known details; omitted vendor fields are reported in
        missing_fields. The disappears scenario returns available once and then
        removes its opening, demonstrating the lookup/booking race.
        """
        client = validate_client(client)
        offer_id = self._offer_id(offer_id)
        with self.store.transaction() as conn:
            offer = self.store.get('provider_offers', offer_id, conn)
            result = self._availability(offer, offer_id, client)
            if offer and offer['scenario'] == 'disappears' and result['available']:
                offer['active'] = False
                self.store.put('provider_offers', offer, conn)
                self.store.log('opening_removed', 'Opening disappeared after availability lookup',
                    {'offer_id':offer_id, 'reason_code':'scenario_disappeared'},
                    conn=conn, key='opening-removed:'+offer_id)
            return result

    def make_booking(self, offer_id: str, client: dict, idempotency_key: str) -> dict:
        """Revalidate and simulate one durable booking submission.

        ``offer_id`` is nonempty text <=128 characters without controls.
        ``client`` uses the documented client schema, with synthetic payment
        references. ``idempotency_key`` is nonempty text <=200 characters and
        identifies an immutable request: reuse with changed details returns
        failed/idempotency_conflict, never another booking. Outcomes include
        status, reason_code, offer_id and relevant validation/booking details.
        A response_lost result remains unknown on replay even though the
        administrative provider ledger contains a successful booking.
        """
        client = validate_client(client)
        key = clean_text(idempotency_key, 'idempotency_key', 200)
        if not key:
            raise ValueError('idempotency_key is required')
        offer_id = self._offer_id(offer_id)
        fingerprint = hashlib.sha256(json.dumps({'offer_id':offer_id,'client':client}, sort_keys=True).encode()).hexdigest()
        with self.store.transaction() as conn:
            existing = self.store.get('provider_submissions', key, conn)
            if existing:
                if existing['fingerprint'] != fingerprint:
                    return dict(status='failed',reason_code='idempotency_conflict',offer_id=offer_id)
                return existing['result']
            offer = self.store.get('provider_offers', offer_id, conn)
            lookup = self._availability(offer, offer_id, client)
            details = dict(offer_id=offer_id, required_fields=lookup['required_fields'], missing_fields=lookup['missing_fields'], constraints=lookup['constraints'])
            if not lookup['available']:
                result = dict(details, status='unavailable', reason_code=lookup['reason_code'])
            elif not lookup['compatible']:
                result = dict(details, status='failed', reason_code=lookup['reason_code'])
            elif lookup['missing_fields']:
                result = dict(details, status='needs_information', reason_code='required_information_missing')
            elif offer['scenario'] == 'payment_failed' or client.get('payment_reference') == 'test_fail':
                result = dict(details, status='payment_failed', reason_code='synthetic_payment_declined')
            elif offer['scenario'] == 'technical_error':
                result = dict(details, status='failed', reason_code='technical_error_known_unsuccessful', retryable=True)
            else:
                booking = dict(id=uuid.uuid4().hex, offer_id=offer_id, client=client, idempotency_key=key, created_at=self.store.clock(), status='confirmed')
                self.store.put('provider_bookings', booking, conn)
                offer['active'] = False
                self.store.put('provider_offers', offer, conn)
                if offer['scenario'] == 'response_lost':
                    result = dict(details, status='outcome_unknown', reason_code='booking_response_lost', retryable=False)
                else:
                    result = dict(details, status='confirmed', reason_code='booking_confirmed', booking_id=booking['id'])
            self.store.put('provider_submissions', dict(id=key, fingerprint=fingerprint, result=result, created_at=self.store.clock()), conn)
            return result
