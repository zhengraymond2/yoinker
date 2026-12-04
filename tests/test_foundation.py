from workflow_support import poll_and_notify, create_watch_and_prepare, reply_traces, prepare_initial_events
"""Software contract checks; these do not evaluate an LLM."""
import tempfile
import unittest
from pathlib import Path

from reservation_lab.domain import clean_text, validate_watch, validate_offer, validate_client
from reservation_lab.storage import Store
from reservation_lab.provider import FakeReservationClient, ReservationClient
from reservation_lab.service import Service


class FoundationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.now = 1000.0
        self.store = Store(Path(self.directory.name) / 'lab.sqlite', clock=lambda: self.now)
        self.provider = FakeReservationClient(self.store)
        self.offer_data = dict(location='Pine Cove', start_date='2027-01-01', end_date='2027-01-03')
        self.client = dict(name='Ada', email='ada@example.test', group_size=2, vehicle_type='car', vehicle_length=4, payment_reference='test_ok')

    def tearDown(self):
        self.directory.cleanup()

    def test_watch_validation(self):
        data = dict(self.offer_data, group_size=2, vehicle_type='car', vehicle_length=4, client={'name': ' Ada '})
        self.assertEqual(validate_watch(data)['client']['name'], 'Ada')
        for update in [{'group_size': True}, {'group_size': 0}, {'vehicle_length': 90}, {'start_date': 'yesterday'}, {'end_date': '2026-01-01'}, {'unknown': 'x'}, {'location': '\x00oops'}]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                validate_watch(dict(data, **update))
        for data in [{'payment_reference':'4111111111111111'}, {'credit_card':'x'}, {'email':'not-an-email'}, {'group_size':'two'}, {'name':'x'*121}]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                validate_client(data, partial=True)

    def test_offer_validation_rejects_invented_fields_and_invalid_constraints(self):
        for update in [{'required_fields':['passport_number']}, {'scenario':'random'}, {'max_group_size':0}, {'expires_at':float('nan')}, {'vehicle_types':['spaceship']}]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                validate_offer(dict(self.offer_data, **update))

    def test_transaction_rolls_back_state_and_work(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction() as conn:
                self.store.put('watches', {'id':'w1'}, conn)
                self.store.enqueue('ping', {}, 'once', conn)
                raise RuntimeError('rollback')
        self.assertEqual(self.store.list('watches'), [])
        self.assertEqual(self.store.jobs(), [])

    def test_event_deduplication_and_restart_lease_recovery(self):
        event = self.store.event('ping', {'n':1}, 'reply-1')
        again = self.store.event('ping', {'n':1}, 'reply-1')
        self.assertEqual(event['id'], again['id'])
        self.assertEqual(len(self.store.events()), 1)
        self.assertEqual(len(self.store.jobs()), 1)
        first = self.store.claim(lease_seconds=5)
        self.assertEqual(first['attempts'], 1)
        self.assertIsNone(self.store.claim())
        self.now += 6
        restarted = Store(self.store.path, clock=lambda:self.now)
        recovered = restarted.claim()
        self.assertEqual(recovered['id'], first['id'])
        self.assertEqual(recovered['attempts'], 2)
        restarted.finish(recovered['id'])
        self.assertIsNone(restarted.claim())
        self.assertEqual(restarted.jobs()[0]['state'], 'done')

    def test_success_provider_state_is_separate_and_idempotent(self):
        offer = self.provider.expose(self.offer_data)
        self.assertIsInstance(self.provider, ReservationClient)
        self.assertEqual(len(self.provider.search(dict(self.offer_data))), 1)
        self.assertEqual(self.store.list('offers'), [])
        result = self.provider.make_booking(offer['id'], self.client, 'attempt-1')
        self.assertEqual(result['status'], 'confirmed')
        self.assertEqual(self.provider.make_booking(offer['id'], self.client, 'attempt-1'), result)
        self.assertEqual(len(self.provider.bookings()), 1)
        self.assertFalse(self.provider.lookup_availability(offer['id'], self.client)['available'])

    def test_vendor_fields_and_compatibility(self):
        offer = self.provider.expose(dict(self.offer_data, required_fields=['phone', 'arrival_time'], max_group_size=2, vehicle_types=['car']))
        lookup = self.provider.lookup_availability(offer['id'], self.client)
        self.assertEqual(lookup['missing_fields'], ['phone', 'arrival_time'])
        self.assertEqual(self.provider.make_booking(offer['id'], self.client, 'missing')['status'], 'needs_information')
        changed = dict(self.client, group_size=3)
        self.assertFalse(self.provider.lookup_availability(offer['id'], changed)['compatible'])
        self.assertEqual(self.provider.make_booking(offer['id'], changed, 'incompatible')['reason_code'], 'group_size_exceeded')
        changed = dict(self.client, vehicle_type='rv')
        self.assertFalse(self.provider.lookup_availability(offer['id'], changed)['compatible'])

    def test_deterministic_provider_outcomes(self):
        scenarios = {'unavailable':'unavailable', 'incompatible':'failed', 'missing_information':'needs_information', 'payment_failed':'payment_failed', 'disappears':'unavailable', 'technical_error':'failed', 'response_lost':'outcome_unknown'}
        for scenario, expected in scenarios.items():
            with self.subTest(scenario=scenario):
                offer = self.provider.expose(dict(self.offer_data, scenario=scenario))
                before = self.provider.lookup_availability(offer['id'], self.client)
                if scenario == 'disappears':
                    self.assertTrue(before['available'])
                result = self.provider.make_booking(offer['id'], self.client, scenario)
                self.assertEqual(result['status'], expected)
                self.assertIn('reason_code', result)
                self.assertEqual(self.provider.make_booking(offer['id'], self.client, scenario), result)
        self.assertEqual(len(self.provider.bookings()), 1)
        self.assertNotIn('booking_id', self.provider.make_booking(offer['id'], self.client, 'response_lost'))

    def test_private_scenarios_and_changed_idempotent_request(self):
        offer = self.provider.expose(self.offer_data)
        public = self.provider.search(self.offer_data)[0]
        self.assertNotIn('scenario', public)
        lookup = self.provider.lookup_availability(offer['id'], self.client)
        self.assertNotIn('scenario', lookup)
        self.provider.make_booking(offer['id'], self.client, 'immutable')
        changed = self.provider.make_booking(offer['id'], dict(self.client, group_size=3), 'immutable')
        self.assertEqual(changed['reason_code'], 'idempotency_conflict')
        self.assertEqual(len(self.provider.bookings()), 1)

    def test_search_filters_known_compatibility_and_rejects_bad_dates(self):
        self.provider.expose(dict(self.offer_data, max_group_size=2, vehicle_types=['car'], max_vehicle_length=6))
        self.assertEqual(len(self.provider.search(dict(self.offer_data, group_size=2, vehicle_type='car', vehicle_length=4))), 1)
        self.assertEqual(self.provider.search(dict(self.offer_data, group_size=3)), [])
        self.assertEqual(self.provider.search(dict(self.offer_data, vehicle_type='rv')), [])
        self.assertEqual(self.provider.search(dict(self.offer_data, vehicle_length=7)), [])
        with self.assertRaises(ValueError):
            self.provider.search(dict(self.offer_data, start_date='tomorrow'))

    def test_search_requires_full_date_containment_with_equal_boundaries_allowed(self):
        opening = self.provider.expose(dict(self.offer_data, start_date='2026-12-29', end_date='2027-01-05'))
        cases = [
            ('strict subset across year', '2026-12-30', '2027-01-04', True),
            ('equal arrival', '2026-12-29', '2027-01-03', True),
            ('equal departure', '2026-12-31', '2027-01-05', True),
            ('equal range', '2026-12-29', '2027-01-05', True),
            ('arrival outside', '2026-12-28', '2027-01-02', False),
            ('departure outside', '2027-01-02', '2027-01-06', False),
            ('opening narrower than watch', '2026-12-28', '2027-01-06', False),
            ('disjoint before', '2026-12-25', '2026-12-28', False),
            ('disjoint after', '2027-01-06', '2027-01-08', False),
        ]
        for label, start, end, matches in cases:
            with self.subTest(label=label):
                found = self.provider.search(dict(self.offer_data, start_date=start, end_date=end))
                self.assertEqual([offer['id'] for offer in found], [opening['id']] if matches else [])

    def test_poll_notifies_once_for_covering_opening_using_requested_stay_dates(self):
        service = Service(self.store, self.provider)
        watch = create_watch_and_prepare(service,dict(self.offer_data, group_size=2, client=self.client))
        opening = self.provider.expose(dict(self.offer_data, start_date='2026-12-29', end_date='2027-01-05'))
        self.assertEqual(poll_and_notify(service), 1)
        self.assertEqual(poll_and_notify(service), 0)
        messages = self.store.list('messages')
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]['status'], 'queued')
        self.assertEqual(messages[0]['body'], 'Pine Cove\nJanuary 1, 2027 – January 3, 2027')
        self.assertEqual(len(self.store.list('conversations')), 1)
        self.assertEqual(self.store.list('conversations')[0]['watch_id'], watch['id'])
        self.assertEqual(self.store.list('conversations')[0]['offer_id'], opening['id'])
        selected = self.store.get('offers', opening['id'])
        self.assertEqual((selected['start_date'], selected['end_date']), ('2026-12-29', '2027-01-05'))

    def test_covering_openings_still_require_location_inventory_and_compatibility(self):
        window = dict(self.offer_data, start_date='2026-12-29', end_date='2027-01-05')
        matching = self.provider.expose(dict(window, location='pine cove'))
        inactive = self.provider.expose(window)
        self.provider.remove(inactive['id'])
        for update in ({'expires_at':self.now}, {'scenario':'unavailable'}, {'location':'Other Lake'},
                       {'max_group_size':1}, {'vehicle_types':['rv']}, {'max_vehicle_length':3}):
            self.provider.expose(dict(window, **update))
        found = self.provider.search(dict(self.offer_data, group_size=2, vehicle_type='car', vehicle_length=4))
        self.assertEqual([offer['id'] for offer in found], [matching['id']])

    def test_missing_geometry_is_vendor_reported(self):
        offer = self.provider.expose(dict(self.offer_data, required_fields=[]))
        lookup = self.provider.lookup_availability(offer['id'], {})
        self.assertEqual(lookup['missing_fields'], ['group_size', 'vehicle_type', 'vehicle_length'])
        self.assertEqual(self.provider.make_booking(offer['id'], {}, 'missing-geometry')['status'], 'needs_information')

    def test_missing_vehicle_is_information_not_incompatibility(self):
        for vehicle in ['rv', 'tent']:
            with self.subTest(vehicle=vehicle):
                offer = self.provider.expose(dict(self.offer_data, vehicle_types=[vehicle]))
                partial = {key:value for key,value in self.client.items() if key != 'vehicle_type'}
                lookup = self.provider.lookup_availability(offer['id'], partial)
                self.assertTrue(lookup['compatible'])
                self.assertIn('vehicle_type', lookup['missing_fields'])
                self.assertEqual(self.provider.make_booking(offer['id'], partial, 'partial-' + vehicle)['status'], 'needs_information')
                supplied = dict(partial, vehicle_type=vehicle)
                self.assertEqual(self.provider.make_booking(offer['id'], supplied, 'complete-' + vehicle)['status'], 'confirmed')

    def test_expiry_overflow_is_validation_error(self):
        with self.assertRaises(ValueError):
            validate_offer(dict(self.offer_data, expires_at=10**400))

    def test_event_job_key_collision_is_rejected_atomically(self):
        self.store.enqueue('unrelated', {'old':True}, 'event:r1')
        with self.assertRaises(ValueError):
            self.store.event('agent_episode', {'conversation_id':'one'}, 'r1')
        self.assertEqual(self.store.events(), [])
        self.assertEqual(len(self.store.jobs()), 1)
        self.assertEqual(self.store.jobs()[0]['kind'], 'unrelated')

    def test_event_job_key_collision_reverse_order_is_rejected(self):
        event = self.store.event('agent_episode', {'conversation_id':'one'}, 'r1')
        with self.assertRaises(ValueError):
            self.store.enqueue('deliver_message', {'message_id':'two'}, 'event:r1')
        self.assertEqual(len(self.store.jobs()), 1)
        self.assertEqual(self.store.jobs()[0]['id'], event['job_id'])
        self.assertEqual(self.store.events()[0]['id'], event['id'])
        self.assertEqual(self.store.enqueue('agent_episode', {'conversation_id':'one'}, 'event:r1'), event['job_id'])
        with self.assertRaises(ValueError):
            self.store.enqueue('agent_episode', {'conversation_id':'changed'}, 'event:r1')

    def test_unicode_scalar_validation_for_watch_client_and_reply(self):
        for invalid in [chr(0xD800), chr(0xDFFF)]:
            with self.subTest(value=hex(ord(invalid))):
                with self.assertRaises(ValueError):
                    validate_watch(dict(self.offer_data, location=invalid, group_size=2))
                with self.assertRaises(ValueError):
                    validate_client({'name':invalid}, partial=True)
                with self.assertRaises(ValueError):
                    clean_text('reply ' + invalid, 'reply', 2000)
        valid = 'Caf' + chr(0xE9) + ' ' + chr(0x1F3D5)
        self.assertEqual(clean_text(valid, 'reply', 2000), valid)
        self.assertEqual(validate_client({'name':valid})['name'], valid)
        self.assertEqual(validate_watch(dict(self.offer_data, location=valid, group_size=2))['location'], valid)

    def test_provider_offer_ids_reject_invalid_inputs_before_sql(self):
        invalid_ids = [None, [], {}, True, '', '   ', 'x' * 129, 'id' + chr(0), 'id' + chr(10), 'id' + chr(9), 'id' + chr(127)]
        for invalid in invalid_ids:
            with self.subTest(value=repr(invalid)):
                for operation in [lambda:self.provider.remove(invalid), lambda:self.provider.lookup_availability(invalid, self.client), lambda:self.provider.make_booking(invalid, self.client, 'invalid-id')]:
                    with self.assertRaises(ValueError):
                        operation()
        offer = self.provider.expose(self.offer_data)
        self.assertEqual(self.provider.lookup_availability(offer['id'], self.client)['offer_id'], offer['id'])
        self.provider.remove(offer['id'])
        self.assertEqual(self.provider.inventory()[0]['id'], offer['id'])
        self.assertFalse(self.provider.inventory()[0]['active'])
        bookable = self.provider.expose(self.offer_data)
        self.assertEqual(self.provider.make_booking(bookable['id'], self.client, 'valid-id')['offer_id'], bookable['id'])

    def test_removed_and_expired_offers(self):
        offer = self.provider.expose(dict(self.offer_data, expires_at=self.now + 5))
        self.now += 6
        self.assertFalse(self.provider.lookup_availability(offer['id'], self.client)['available'])
        offer = self.provider.expose(self.offer_data)
        self.provider.remove(offer['id'])
        self.assertFalse(self.provider.lookup_availability(offer['id'], self.client)['available'])

    def test_reset_clears_app_and_provider(self):
        offer = self.provider.expose(self.offer_data)
        self.provider.make_booking(offer['id'], self.client, 'success')
        self.store.put('watches', {'id':'watch'})
        self.store.event('ping', {}, 'one')
        self.store.reset()
        self.assertEqual(self.provider.inventory(), [])
        self.assertEqual(self.provider.bookings(), [])
        self.assertEqual(self.store.events(), [])
        self.assertEqual(self.store.list('watches'), [])


if __name__ == '__main__':
    unittest.main()
