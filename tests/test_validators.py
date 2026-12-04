from workflow_support import poll_and_notify, create_watch_and_prepare, reply_traces, prepare_initial_events, with_guidance
"""Saved-profile validation and agent integration; no external services are used."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from reservation_lab.agent import Agent, TOOL_SCHEMAS
from reservation_lab.scripted import ScriptedModel
from reservation_lab.clients.mail import SimulatedMailTransport
from reservation_lab.prompting import open_stage
from reservation_lab.provider import FakeReservationClient
from reservation_lab.service import Service
from reservation_lab.db.storage import Store


WATCH = dict(location='Lake', start_date='2035-07-01', end_date='2035-07-03', group_size=2)


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'lab.sqlite')
        self.provider = FakeReservationClient(self.store)
        self.service = Service(self.store, self.provider, SimulatedMailTransport())
        self.user = {'id':'google_ada', 'name':'Ada', 'email':'ada@example.test', 'phone':'',
                     'address':'', 'preferences':'', 'arrival_time':''}
        self.store.put('accounts', self.user)

    def payment(self, user_id=None):
        return self.store.put('payment_methods', {'id':'pm_saved_private',
            'user_id':user_id or self.user['id'], 'provider':'stripe', 'wallet':'apple_pay',
            'last4':'4242', 'brand':'visa', 'exp_month':12, 'exp_year':2099})

    def watch(self):
        # Match profile-sourced booking data without depending on the sign-in UI.
        client = {key:self.user.get(key,'') for key in ('name','email','phone','arrival_time')}
        return create_watch_and_prepare(self.service,dict(WATCH,client=dict(client,payment_reference='test_ok')),
                                         user_id=self.user['id'])

    def test_watch_uses_the_normalized_persisted_account_id(self):
        watch = create_watch_and_prepare(self.service,dict(WATCH,client={'email':self.user['email']}),
                                          user_id=' '+self.user['id']+' ')
        self.assertEqual(watch['user_id'],self.user['id'])

    def test_unknown_user_cannot_leave_orphaned_watch_or_client_records(self):
        with self.assertRaisesRegex(ValueError,'Unknown registered user'):
            create_watch_and_prepare(self.service,WATCH,user_id='unknown')
        self.assertEqual(self.store.list('watches'),[])
        self.assertEqual(self.store.list('clients'),[])

    def episode(self, watch=None):
        watch = watch or self.watch()
        conversation = self.opening(watch)
        for message in self.store.list('messages'):
            if message['status']=='queued':
                self.service.deliver(message['id'])
        event = self.service.reply(conversation['id'], 'Please reserve this opening.')
        return conversation, event

    def opening(self, watch=None):
        watch = watch or self.watch()
        self.provider.expose(dict(location='Lake', start_date='2035-07-01', end_date='2035-07-03',
            required_fields=['name','email','payment_reference']))
        poll_and_notify(self.service)
        return next(c for c in self.store.list('conversations') if c['watch_id']==watch['id'] and c.get('offer_id'))

    def test_saved_account_is_checked_instead_of_synthetic_booking_reference(self):
        result = self.service.validate_user_details(self.user['id'])
        self.assertFalse(result['valid'])
        self.assertEqual(result['status'], 'needs_information')
        self.assertEqual(result['missing_fields'], ['payment_method'])
        self.assertEqual(result['profile_path'], '/profile')
        self.assertEqual(result['required_fields'], ['name','email','payment_method'])
        self.payment()
        self.assertTrue(self.service.validate_user_details(self.user['id'])['valid'])

    def test_empty_or_invalid_registered_name_and_email_are_missing(self):
        self.payment()
        for values in ({'name':'  ', 'email':''}, {'name':None, 'email':'invalid'}):
            with self.subTest(values=values):
                self.store.put('accounts', dict(self.user, **values))
                self.assertEqual(self.service.validate_user_details(self.user['id'])['missing_fields'], ['name','email'])

    def test_payment_must_belong_to_this_user_and_results_exclude_private_data(self):
        self.payment('google_other')
        self.assertFalse(self.service.validate_user_details(self.user['id'])['valid'])
        self.payment()
        result = self.service.validate_user_details(self.user['id'])
        for private in ('pm_saved_private','4242',self.user['email']):
            self.assertNotIn(private, json.dumps(result))

    def test_unknown_or_malformed_user_ids_do_not_validate(self):
        result = self.service.validate_user_details('unknown')
        self.assertFalse(result['valid'])
        self.assertEqual(result['reason_code'], 'user_not_found')
        for value in ('', ' ', None, 42, 'id\nother'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.service.validate_user_details(value)

    def test_watch_creation_defers_missing_details_until_an_opening(self):
        watch = self.watch()
        self.assertEqual(watch['state'], 'active')
        self.assertNotIn('user_validation', watch)
        self.assertNotIn('validate_user_details', [t['name'] for t in self.store.list('traces')])
        for message in self.store.list('messages'):
            self.assertNotIn('/profile', message['body'])
            self.assertNotIn('payment method', message['body'])
        self.assertEqual(self.store.list('conversations')[0]['state'], 'waiting_for_opening')
        self.assertEqual(self.service.poll(), 0)

        conversation = self.opening(watch)
        traces = [t for t in self.store.list('traces') if t['conversation_id']==conversation['id']]
        validation = next(t for t in traces if t['name']=='validate_user_details')
        self.assertEqual(validation['result']['missing_fields'], ['payment_method'])
        reminder = next(m for m in self.store.list('messages') if m['conversation_id']==conversation['id'])
        self.assertIn('payment method', reminder['body'])
        self.assertIn('/profile', reminder['body'])
        self.assertNotIn('test_ok', reminder['body'])
        self.service.deliver(reminder['id'])
        self.assertEqual(self.store.get('messages',reminder['id'])['status'], 'delivered')

    def test_watch_can_be_created_without_any_profile_or_client_details(self):
        self.store.put('accounts', {'id':self.user['id']})
        watch = create_watch_and_prepare(self.service, WATCH, user_id=self.user['id'])
        self.assertEqual(watch['state'], 'active')
        self.assertNotIn('user_validation', watch)
        self.assertEqual(self.store.list('messages'), [])
        self.assertNotIn('validate_user_details', [t['name'] for t in self.store.list('traces')])

    def test_registered_opening_uses_account_email_without_client_details(self):
        watch = create_watch_and_prepare(self.service, WATCH, user_id=self.user['id'])
        conversation = self.opening(watch)
        self.assertEqual(conversation['state'], 'waiting_information')
        notice = next(m for m in self.store.list('messages') if m['conversation_id']==conversation['id'])
        self.assertEqual(notice['to'], self.user['email'])

    def test_validator_cannot_check_setup_without_an_opening(self):
        watch = self.service.create_watch(WATCH, user_id=self.user['id'])
        conversation = next(c for c in self.store.list('conversations') if c['watch_id']==watch['id'])
        event = next(e for e in self.store.events() if e['kind']=='agent_episode')
        class PrematureValidation:
            def respond(model, context, history, tools):
                return {'calls':[{'id':'early-check','name':'validate_user_details',
                                  'arguments':{'user_id':context['user_id']}}]}
        result = Agent(self.store, self.provider, with_guidance(PrematureValidation()), tool_budget=2).run(conversation['id'], event['id'])
        self.assertEqual(result['state'], 'budget_exhausted')
        self.assertEqual(self.store.list('traces')[-1]['result']['reason_code'], 'invalid_arguments')
        self.assertEqual(self.store.list('messages'), [])

    def test_setup_reply_still_waits_without_validating_missing_details(self):
        self.watch()
        notice = self.store.list('messages')[0]
        self.service.deliver(notice['id'])
        event = self.service.reply(notice['conversation_id'], 'Thanks, keep watching.')
        result = Agent(self.store, self.provider, ScriptedModel()).run(notice['conversation_id'], event['id'])
        self.assertEqual(result['state'], 'waiting_for_opening')
        self.assertNotIn('validate_user_details', [t['name'] for t in self.store.list('traces')])
        self.assertEqual(len([m for m in self.store.list('messages') if m['direction']=='outbound']), 1)

    def test_complete_user_gets_initial_watch_email_and_polling_continues(self):
        self.payment()
        watch = create_watch_and_prepare(self.service, dict(WATCH, vehicle_type='rv', vehicle_length=24,
            preferences='Quiet site', client={'name':'Ada','email':self.user['email']}), user_id=self.user['id'])
        self.assertNotIn('user_validation', watch)
        messages = self.store.list('messages')
        self.assertEqual(len(messages), 1)
        notice = messages[0]
        self.assertEqual(notice['to'], self.user['email'])
        self.assertEqual(notice['status'], 'queued')
        for value in ('watch', WATCH['location'], WATCH['start_date'], WATCH['end_date'], '2', 'rv', '24', 'Quiet site'):
            self.assertIn(value, notice['body'])
        self.assertNotIn('/profile', notice['body'])
        self.assertEqual(self.store.list('conversations')[0]['state'], 'waiting_for_opening')
        self.assertEqual(self.store.get('watches', watch['id'])['state'], 'active')
        self.assertEqual(self.store.list('attempts'), [])
        self.provider.expose(dict(location=WATCH['location'], start_date=WATCH['start_date'], end_date=WATCH['end_date'],
            vehicle_types=['rv'], max_vehicle_length=30,
            required_fields=['name','email','payment_reference']))
        self.assertEqual(poll_and_notify(self.service), 1)
        self.assertEqual(len(self.store.list('messages')), 2)

    def test_initial_watch_email_survives_restart_and_event_replay(self):
        self.payment()
        self.watch()
        self.assertEqual(len(self.store.list('messages')), 1)
        notice = self.store.list('messages')[0]
        event = next(e for e in self.store.events() if e['payload'].get('trigger') == 'watch_created')
        restarted = Store(Path(self.tmp.name) / 'lab.sqlite')
        service = Service(restarted, mail_transport=SimulatedMailTransport())
        Agent(restarted, service.provider, ScriptedModel()).run(notice['conversation_id'], event['id'])
        self.assertEqual(len(restarted.list('messages')), 1)
        service.deliver(notice['id'])
        self.assertEqual(restarted.get('messages', notice['id'])['status'], 'delivered')

    def test_missing_email_never_invents_a_recipient(self):
        self.user['email'] = ''
        self.store.put('accounts',self.user)
        watch = self.watch()
        self.opening(watch)
        validation = next(t for t in self.store.list('traces') if t['name']=='validate_user_details')
        self.assertIn('email',validation['result']['missing_fields'])
        self.assertEqual(self.store.list('messages'), [])

    def test_deleted_watch_cancels_its_profile_reminder(self):
        watch = self.watch()
        conversation = self.opening(watch)
        self.service.delete_watch(watch['id'])
        reminder = next(m for m in self.store.list('messages') if m['conversation_id']==conversation['id'])
        self.assertEqual(reminder['status'], 'cancelled')
        self.service.deliver(reminder['id'])
        self.assertEqual(self.store.get('messages',reminder['id'])['status'], 'cancelled')

    def test_delivery_preserves_the_model_authored_message_after_profile_changes(self):
        conversation = self.opening()
        reminder = next(m for m in self.store.list('messages') if m['conversation_id']==conversation['id'])
        original=reminder['body']
        self.payment()
        self.service.deliver(reminder['id'])
        self.assertEqual(self.store.get('messages',reminder['id'])['status'],'delivered')
        self.assertEqual(self.store.get('messages',reminder['id'])['body'],original)

    def test_queued_reminders_do_not_thread_different_watches_together(self):
        self.opening()
        self.opening()
        for reminder in self.store.list('messages'):
            self.service.deliver(reminder['id'])
        for reminder in self.store.list('messages'):
            self.assertEqual(reminder['status'],'delivered')
            self.assertNotIn('in_reply_to',reminder)
            self.assertNotIn('references',reminder)

    def test_agent_calls_validator_then_emails_missing_details_and_stops(self):
        conversation, event = self.episode()
        result = Agent(self.store,self.provider,ScriptedModel(authorize=True)).run(conversation['id'],event['id'])
        self.assertEqual(result['state'], 'waiting_information')
        traces = reply_traces(self.store)
        self.assertEqual([t['name'] for t in traces], ['validate_user_details','contact_user'])
        self.assertEqual(traces[0]['arguments'], {'user_id':self.user['id']})
        self.assertEqual(self.store.list('attempts'), [])
        notice = next(m for m in self.store.list('messages') if m['status']=='queued')
        self.assertIn('payment method',notice['body'])
        self.assertIn('/profile',notice['body'])
        Agent(self.store,self.provider,ScriptedModel()).run(conversation['id'],event['id'])
        self.assertEqual(len(reply_traces(self.store)), 2)

    def test_agent_exposes_owner_id_and_rejects_other_users(self):
        self.payment()
        conversation, event = self.episode()
        seen = []
        class WrongUser:
            def respond(model,context,history,tools):
                seen.append(copy.deepcopy(context))
                return {'calls':[{'id':'wrong-user','name':'validate_user_details',
                                  'arguments':{'user_id':'google_other'}}]}
        Agent(self.store,self.provider,with_guidance(WrongUser()),tool_budget=2).run(conversation['id'],event['id'])
        self.assertEqual(seen[0]['user_id'],self.user['id'])
        self.assertEqual(reply_traces(self.store)[0]['result']['reason_code'],'invalid_arguments')
        self.assertNotIn('pm_saved_private',json.dumps(seen))

    def test_profile_completion_allows_a_later_reply_to_book(self):
        conversation, event = self.episode()
        Agent(self.store,self.provider,ScriptedModel()).run(conversation['id'],event['id'])
        self.payment()
        for message in self.store.list('messages'):
            if message['status']=='queued': self.service.deliver(message['id'])
        event = self.service.reply(conversation['id'],'Payment is saved. Please reserve it.')
        result = Agent(self.store,self.provider,ScriptedModel(authorize=True)).run(conversation['id'],event['id'])
        self.assertEqual(result['state'],'confirmed')
        self.assertEqual(len(self.store.list('attempts')),1)
        traces = [t['name'] for t in reply_traces(self.store) if t['episode_id']==result['id']]
        self.assertEqual(traces, ['validate_user_details','lookup_availability','make_booking','contact_user'])

    def test_confirmed_followup_validates_without_changing_known_booking(self):
        self.payment()
        conversation, event = self.episode()
        Agent(self.store,self.provider,ScriptedModel(authorize=True)).run(conversation['id'],event['id'])
        for message in self.store.list('messages'):
            if message['status']=='queued': self.service.deliver(message['id'])
        with self.store.transaction() as conn:
            conn.execute('DELETE FROM payment_methods')
        event = self.service.reply(conversation['id'],'Did you book the reservation?')
        result = Agent(self.store,self.provider,ScriptedModel()).run(conversation['id'],event['id'])
        self.assertEqual(result['state'],'confirmed')
        self.assertEqual(self.store.get('watches',conversation['watch_id'])['state'],'confirmed')
        self.assertEqual(len(self.store.list('attempts')),1)
        traces = [t['name'] for t in reply_traces(self.store) if t['episode_id']==result['id']]
        self.assertEqual(traces,['validate_user_details','contact_user'])
        notice = next(m for m in self.store.list('messages') if m['status']=='queued')['body']
        self.assertIn('confirmed',notice)
        self.assertIn('future',notice)

    def test_booking_rechecks_details_even_if_the_model_skips_validator(self):
        conversation, event = self.episode()
        class SkipValidation(ScriptedModel):
            def respond(model,context,history,tools):
                return super().respond(dict(context,user_id=None),history,tools)
        result = Agent(self.store,self.provider,SkipValidation(authorize=True)).run(conversation['id'],event['id'])
        self.assertEqual(result['state'],'waiting_information')
        self.assertEqual(self.store.list('attempts'),[])
        self.assertEqual(self.provider.bookings(),[])

    def test_payment_removed_after_validation_blocks_booking(self):
        self.payment()
        conversation, event = self.episode()
        store = self.store
        class RemovedPayment(ScriptedModel):
            def respond(model,context,history,tools):
                result = super().respond(context,history,tools)
                if result['calls'][0]['name']=='make_booking':
                    with store.transaction() as conn:
                        conn.execute('DELETE FROM payment_methods')
                return result
        result = Agent(self.store,self.provider,RemovedPayment(authorize=True)).run(conversation['id'],event['id'])
        self.assertEqual(result['state'],'waiting_information')
        self.assertEqual(self.store.list('attempts'),[])

    def test_validator_tool_and_prompts_are_part_of_actual_agent_contract(self):
        schema = next(t for t in TOOL_SCHEMAS if t['name']=='validate_user_details')
        self.assertEqual(schema['parameters']['required'],['user_id'])
        self.assertFalse(schema['parameters']['additionalProperties'])
        opened=open_stage('watch')
        self.assertIn('tools/validate_user_details.md',opened['resources'])
        prompt=opened['content']
        for text in ('# Tool: validate_user_details','`user_id`','payment_method','/profile'):
            self.assertIn(text,prompt)


if __name__ == '__main__':
    unittest.main()
