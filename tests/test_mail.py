"""Offline transport boundary tests. No SMTP/IMAP connections are made."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from reservation_lab.mail import (MailSettings, SMTPIMAPTransport, SimulatedMailTransport,
    DeliveryFailed, DeliveryUnknown, load_dotenv, parse_reply)
from reservation_lab.service import Service
from reservation_lab.storage import Store
from reservation_lab.worker import Worker


class StubMail:
    status = {'mode':'real','configured':True,'reason':'SMTP and IMAP configured'}
    account_id = 'test-mailbox'
    poll_interval = 30
    def __init__(self): self.sent=[]; self.incoming=[]; self.failure=None
    def send(self, message):
        self.sent.append(dict(message))
        if self.failure: raise self.failure
        return {'status':'smtp_accepted'}
    def receive(self, **kwargs): return self.incoming


class MailTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.store=Store(Path(self.tmp.name)/'mail.sqlite', clock=lambda:1000)
        self.transport=StubMail()
        self.service=Service(self.store,mail_transport=self.transport)
        self.watch=self.service.create_watch({'location':'Lake','start_date':'2035-07-01','end_date':'2035-07-03',
            'group_size':2,'vehicle_type':'car','vehicle_length':4,'client':{'name':'Ada','email':'rwen6228@gmail.com','payment_reference':'test_ok'}})
        self.offer=self.service.provider.expose({'location':'Lake','start_date':'2035-07-01','end_date':'2035-07-03'})
        self.service.poll()
        self.message=self.store.list('messages')[0]
        self.conversation=self.store.list('conversations')[0]

    def test_unconfigured_is_queued_not_simulated_or_finished(self):
        service=Service(self.store)
        worker=Worker(service)
        worker.tick()
        self.assertEqual(self.store.get('messages',self.message['id'])['status'],'queued')
        self.assertTrue(any(j['state']=='queued' for j in self.store.jobs()))
        self.assertEqual(service.snapshot()['mail']['mode'],'unconfigured')

    def test_smtp_acceptance_is_distinct_and_replay_safe(self):
        self.service.deliver(self.message['id']); self.service.deliver(self.message['id'])
        message=self.store.get('messages',self.message['id'])
        self.assertEqual(message['status'],'sent')
        self.assertEqual(len(self.transport.sent),1)
        self.assertEqual(self.transport.sent[0]['subject'],'Reservation at Lake')
        self.assertEqual(self.transport.sent[0]['body'],'Lake\nJuly 1, 2035 – July 3, 2035\n')
        for technical in ('AUTHORIZE','DETAILS','simulated','Reservation Lab',self.offer['id']):
            self.assertNotIn(technical,self.transport.sent[0]['body'])
        self.assertEqual(self.transport.sent[0]['to'],'rwen6228@gmail.com')
        self.assertTrue(any(l['kind']=='email_sent' for l in self.store.logs()))

    def test_unknown_send_and_interrupted_send_never_resubmit(self):
        self.transport.failure=DeliveryUnknown('send response lost')
        self.service.deliver(self.message['id'])
        self.service.deliver(self.message['id'])
        self.assertEqual(self.store.get('messages',self.message['id'])['status'],'delivery_unknown')
        self.assertEqual(len(self.transport.sent),1)
        record=dict(self.message,status='sending'); self.store.put('messages',record)
        self.service.deliver(record['id'])
        self.assertEqual(len(self.transport.sent),1)
        self.assertEqual(self.store.get('messages',record['id'])['status'],'delivery_unknown')

    def test_known_send_failure_is_retryable_and_redacted(self):
        self.transport.failure=DeliveryFailed('secret-password-and-user-content')
        with self.assertRaises(RuntimeError): self.service.deliver(self.message['id'])
        self.assertEqual(self.store.get('messages',self.message['id'])['status'],'queued')
        self.assertNotIn('secret-password',json.dumps(self.service.snapshot()))

    def incoming(self, **updates):
        self.service.deliver(self.message['id'])
        message=self.store.get('messages',self.message['id'])
        data={'source_id':'1:23','uid_validity':'1','uid':23,'message_id':'<reply@example.test>',
              'references':[message['email_message_id']],'in_reply_to':[message['email_message_id']],'sender':'rwen6228@gmail.com',
              'body':'AUTHORIZE '+self.offer['id']+'\nDETAILS {"phone":"+1 555 010 0123"}\nPlease reserve.'}
        data.update(updates); return data

    def test_correlated_real_reply_is_atomic_and_deduplicated(self):
        self.transport.incoming=[self.incoming()]
        self.assertEqual(self.service.receive_emails(),1)
        self.assertEqual(self.service.receive_emails(),0)
        self.assertEqual(len(self.store.events()),1)
        self.assertEqual(len([m for m in self.store.list('messages') if m['direction']=='inbound']),1)
        client=self.store.get('clients',self.watch['client_id'])
        self.assertEqual(client['details']['phone'],'+1 555 010 0123')
        self.assertEqual(self.store.get('conversations',self.conversation['id'])['authorization']['offer_id'],self.offer['id'])
        self.assertEqual(self.store.get('mail_cursors','test-mailbox')['last_uid'],23)

    def test_wrong_sender_unrelated_echo_and_duplicate_message_id_are_ignored(self):
        original=self.incoming()
        self.transport.incoming=[dict(original,sender='attacker@example.test')]
        self.assertEqual(self.service.receive_emails(),0)
        self.assertFalse(self.store.events())
        self.transport.incoming=[dict(original,source_id='1:24',uid=24,references=['<unrelated>'],in_reply_to=['<unrelated>'])]
        self.assertEqual(self.service.receive_emails(),0)
        self.transport.incoming=[dict(original,source_id='1:25',uid=25)]
        self.assertEqual(self.service.receive_emails(),1)
        self.transport.incoming=[dict(original,source_id='1:26',uid=26)]
        self.assertEqual(self.service.receive_emails(),0)
        self.assertEqual(len(self.store.events()),1)

    def test_quoted_authorization_does_not_authorize(self):
        self.transport.incoming=[self.incoming(body='book it\n\nOn Tuesday, App wrote:\nAUTHORIZE '+self.offer['id'])]
        self.assertEqual(self.service.receive_emails(),1)
        self.assertIsNone(self.store.get('conversations',self.conversation['id'])['authorization'])

    def test_reply_parser_rejects_bad_details_and_quoted_commands(self):
        parsed=parse_reply('Hello\n> AUTHORIZE abc\nDETAILS {"group_size":20}','abc')
        self.assertFalse(parsed['authorize']); self.assertEqual(parsed['client_updates'],{})
        with self.assertRaises(ValueError): parse_reply('DETAILS {"credit_card":"123"}','abc')
        with self.assertRaises(ValueError): parse_reply('DETAILS []','abc')

    def test_config_and_dotenv_are_validated_without_expansion_or_leaks(self):
        path=Path(self.tmp.name)/'.env'; path.write_text('MAIL_USER=test@example.test\nMAIL_PASSWORD="$(echo unsafe)"\nSMTP_PORT=465\n')
        with patch.dict(os.environ,{'MAIL_USER':'keep@example.test'},clear=True):
            load_dotenv(path)
            settings=MailSettings.from_env()
            self.assertEqual(settings.smtp_user,'keep@example.test')
            self.assertEqual(settings.smtp_password,'$(echo unsafe)')
            self.assertNotIn('unsafe',repr(settings))
            self.assertTrue(settings.configured)
        with patch.dict(os.environ,{'SMTP_PORT':'bad'},clear=True):
            with self.assertRaises(ValueError): MailSettings.from_env()

    def test_simulated_transport_is_explicit(self):
        service=Service(self.store,mail_transport=SimulatedMailTransport())
        service.deliver(self.message['id'])
        message=self.store.get('messages',self.message['id'])
        self.assertEqual(message['status'],'delivered'); self.assertEqual(message['transport'],'simulated')

    def test_legacy_recipient_upgrade_preserves_history_and_queues_once(self):
        client=self.store.get('clients',self.watch['client_id']); client['details']['email']='sam@example.test'; client.pop('mail_schema_version',None); self.store.put('clients',client)
        old=dict(self.message,status='delivered'); self.store.put('messages',old)
        self.service.prepare_real_email(); self.service.prepare_real_email()
        self.assertEqual(self.store.get('clients',client['id'])['details']['email'],'rwen6228@gmail.com')
        self.assertEqual(self.store.get('messages',old['id'])['status'],'delivered')
        self.assertEqual(len([m for m in self.store.list('messages') if m.get('dedupe_key','').startswith('upgrade:')]),1)

    def test_deleting_watch_cancels_pending_mail_and_preserves_history(self):
        self.service.delete_watch(self.watch['id'])
        self.service.delete_watch(self.watch['id'])
        self.service.deliver(self.message['id'])
        self.assertEqual(self.store.get('watches',self.watch['id'])['state'],'deleted')
        self.assertEqual(self.store.get('messages',self.message['id'])['status'],'cancelled')
        self.assertFalse(self.transport.sent)
        self.assertEqual(len(self.store.list('conversations')),1)
        self.assertEqual(len([l for l in self.store.logs() if l['kind']=='watch_deleted']),1)

    def test_deleted_watch_reply_is_ignored_without_an_event(self):
        incoming=self.incoming()
        self.service.delete_watch(self.watch['id'])
        self.transport.incoming=[incoming]
        self.assertEqual(self.service.receive_emails(),0)
        self.assertFalse(self.store.events())
        self.assertEqual(self.store.get('mail_cursors','test-mailbox')['last_uid'],23)

    def test_recipient_reply_reconciles_unknown_outgoing_without_resending(self):
        self.transport.failure=DeliveryUnknown('lost response')
        self.service.deliver(self.message['id'])
        message=self.store.get('messages',self.message['id'])
        self.transport.incoming=[{'source_id':'1:25','uid_validity':'1','uid':25,'message_id':'<received-reply>',
            'references':[message['email_message_id']],'sender':'rwen6228@gmail.com','body':'Please wait.'}]
        self.assertEqual(self.service.receive_emails(),1)
        message=self.store.get('messages',message['id'])
        self.assertEqual(message['status'],'sent')
        self.assertEqual(message['delivery_reason'],'recipient_reply_received')
        self.assertEqual(len(self.transport.sent),1)
        sent=next(entry for entry in self.service.snapshot()['daemon_logs'] if entry['kind']=='email_sent')
        self.assertEqual(sent['email']['body'],self.transport.sent[0]['body'])

    def test_receipt_cursor_and_reply_rollback_together(self):
        self.transport.incoming=[self.incoming()]
        original=self.store.event
        with patch.object(self.store,'event',side_effect=RuntimeError('crash before event commit')):
            with self.assertRaises(RuntimeError): self.service.receive_emails()
        self.assertFalse(self.store.events())
        self.assertFalse(self.store.list('mail_receipts'))
        self.assertIsNone(self.store.get('mail_cursors','test-mailbox'))
        self.assertEqual(self.service.receive_emails(),1)
        self.assertEqual(len(self.store.events()),1)

    def test_watch_recipient_is_independent_of_application_mailbox(self):
        client=self.store.get('clients',self.watch['client_id'])
        client['details']['email']='another-user@example.test'; self.store.put('clients',client)
        self.service.deliver(self.message['id'])
        self.assertEqual(self.transport.sent[0]['to'],'another-user@example.test')
        message=self.store.get('messages',self.message['id'])
        self.transport.incoming=[{'source_id':'1:30','uid_validity':'1','uid':30,'message_id':'<another-reply>',
            'references':[message['email_message_id']],'sender':'another-user@example.test','body':'Please wait.'}]
        self.assertEqual(self.service.receive_emails(),1)

    def test_malformed_newer_reply_revokes_authorization_and_supersedes_decision(self):
        from reservation_lab.agent import Agent, ScriptedModel
        incoming=self.incoming(body='Please wait\nDETAILS {bad}')
        prior=self.service.reply(self.conversation['id'],'Book this offer.',authorize=True,offer_id=self.offer['id'])
        before=self.store.get('conversations',self.conversation['id'])['inbound_revision']
        service=self.service; transport=self.transport
        class NewInvalidReply(ScriptedModel):
            def respond(self,context,history,tools):
                response=super().respond(context,history,tools)
                if response['calls'][0]['name']=='make_booking':
                    transport.incoming=[incoming]
                    service.receive_emails()
                return response
        episode=Agent(self.store,self.service.provider,NewInvalidReply()).run(self.conversation['id'],prior['id'])
        self.assertEqual(episode['state'],'superseded')
        conversation=self.store.get('conversations',self.conversation['id'])
        self.assertGreater(conversation['inbound_revision'],before)
        self.assertIsNone(conversation['authorization'])
        self.assertFalse(self.store.list('attempts'))
        self.assertFalse(self.service.provider.bookings())

    def test_demo_migration_runs_once_and_does_not_reroute_future_recipients(self):
        self.service.prepare_real_email()
        future=self.service.create_watch({'location':'Other','start_date':'2035-07-01','end_date':'2035-07-03',
            'group_size':2,'client':{'email':'sam@example.test'}})
        self.service.prepare_real_email()
        self.assertEqual(self.store.get('clients',future['client_id'])['details']['email'],'sam@example.test')

    def test_snapshot_reports_actual_daemon_mode_and_heartbeat_separately(self):
        Worker(Service(self.store,mail_transport=SimulatedMailTransport()))
        status=self.service.snapshot()['mail']
        self.assertEqual(status['configured_mode'],'real')
        self.assertEqual(status['daemon_mode'],'simulated')
        self.assertTrue(status['daemon_fresh'])
        self.assertEqual(status['daemon_model_kind'],'unconfigured')
        from reservation_lab.agent import ScriptedModel
        Worker(self.service,model=ScriptedModel())
        self.assertEqual(self.service.snapshot()['mail']['daemon_model_kind'],'scripted_offline')
        self.store.clock=lambda:2000
        self.assertFalse(self.service.snapshot()['mail']['daemon_fresh'])

    def test_current_schema_recipient_is_never_mistaken_for_legacy_demo(self):
        client=self.store.get('clients',self.watch['client_id'])
        client['details']['email']='sam@example.test'; self.store.put('clients',client)
        self.service.prepare_real_email()
        self.assertEqual(self.store.get('clients',client['id'])['details']['email'],'sam@example.test')

    def test_invalid_reply_message_id_replay_cannot_revoke_newer_authorization(self):
        invalid=self.incoming(body='Please wait\nDETAILS {bad}')
        self.transport.incoming=[invalid]
        self.assertEqual(self.service.receive_emails(),0)
        valid=dict(invalid,source_id='1:24',uid=24,message_id='<new-valid-reply>',body='AUTHORIZE '+self.offer['id'])
        self.transport.incoming=[valid]
        self.assertEqual(self.service.receive_emails(),1)
        before=self.store.get('conversations',self.conversation['id'])
        queued=len([m for m in self.store.list('messages') if m.get('status')=='queued'])
        self.transport.incoming=[dict(invalid,source_id='2:40',uid_validity='2',uid=40)]
        self.assertEqual(self.service.receive_emails(),0)
        after=self.store.get('conversations',self.conversation['id'])
        self.assertEqual(after['authorization'],before['authorization'])
        self.assertEqual(after['inbound_revision'],before['inbound_revision'])
        self.assertEqual(len([m for m in self.store.list('messages') if m.get('status')=='queued']),queued)

    def test_sent_snapshot_is_persisted_before_transport_and_used_by_logs(self):
        store=self.store
        class InspectingTransport(StubMail):
            def send(transport,message):
                saved=store.get('messages',message['id'])
                self.assertEqual(saved['sent_body'],message['body'])
                self.assertEqual(saved['sent_subject'],message['subject'])
                self.assertEqual(saved['status'],'sending')
                return super().send(message)
        transport=InspectingTransport(); self.service.mail_transport=transport
        self.service.deliver(self.message['id'])
        saved=self.store.get('messages',self.message['id'])
        saved['body']='An edited stored draft is not what was sent.'
        self.store.put('messages',saved)
        entry=next(log for log in self.service.snapshot()['daemon_logs'] if log['kind']=='email_sent')
        self.assertEqual(entry['email'],{'to':'rwen6228@gmail.com','subject':transport.sent[0]['subject'],
                         'body':transport.sent[0]['body'],'content_source':'sent_snapshot'})
        self.assertEqual(set(entry['email']),{'to','subject','body','content_source'})

    def test_legacy_sent_email_log_uses_only_recorded_content_without_reconstruction(self):
        legacy={'id':'legacy-sent','direction':'outbound','conversation_id':self.conversation['id'],
                'status':'sent','body':'The old stored email body.','to':'historic@example.test'}
        self.store.put('messages',legacy)
        self.store.log('email_sent','Historical send',{'message_id':legacy['id']})
        entry=next(log for log in self.service.snapshot()['daemon_logs'] if log['kind']=='email_sent')
        self.assertEqual(entry['email'],{'to':'historic@example.test','subject':'',
                         'body':legacy['body'],'content_source':'legacy_stored'})
        self.assertNotIn('sent_body',self.store.get('messages',legacy['id']))
        self.assertFalse(self.transport.sent)

    def test_friendly_consent_is_exact_and_correlated_to_current_client_details(self):
        for text in ('Yes, book this reservation.','YES, BOOK THIS RESERVATION!', 'yes, book this reservation'):
            with self.subTest(text=text): self.assertTrue(parse_reply(text,self.offer['id'])['authorize'])
        for text in ('book it','yes','Yes, book this reservation?', 'No, do not book this reservation.', 'Yes, book this reservation. Actually, wait.',
                     'Yes, book this reservation.\nOnly if all eight of us fit.', '"Yes, book this reservation."'):
            with self.subTest(text=text): self.assertFalse(parse_reply(text,self.offer['id'])['authorize'])
        for text in ('> Yes, book this reservation.','On Tuesday, App wrote:\nYes, book this reservation.'):
            with self.subTest(text=text):
                try: result=parse_reply(text,self.offer['id'])
                except ValueError: continue
                self.assertFalse(result['authorize'])
        self.transport.incoming=[self.incoming(body='Yes, book this reservation.')]
        self.assertEqual(self.service.receive_emails(),1)
        conversation=self.store.get('conversations',self.conversation['id'])
        client=self.store.get('clients',self.watch['client_id'])
        self.assertEqual(conversation['authorization'],{'offer_id':self.offer['id'],'client_version':client['version']})

    def test_friendly_consent_cannot_approve_a_changed_snapshot(self):
        incoming=self.incoming(body='Yes, book this reservation.')
        client=self.store.get('clients',self.watch['client_id'])
        client['details']['group_size']=3; client['version']+=1
        self.store.put('clients',client)
        self.transport.incoming=[incoming]
        self.assertEqual(self.service.receive_emails(),1)
        self.assertIsNone(self.store.get('conversations',self.conversation['id'])['authorization'])

    def test_follow_up_payload_does_not_add_commands_or_simulation_boilerplate(self):
        self.service.deliver(self.message['id'])
        with self.store.transaction() as conn:
            followup=self.service._queue_message(conn,self.conversation['id'],'Please tell me your arrival time.','customer-question')
        self.service.deliver(followup['id'])
        self.assertEqual(self.transport.sent[-1]['body'],'Please tell me your arrival time.\n')
        self.assertEqual(self.transport.sent[-1]['subject'],'Reservation at Lake')
        self.assertEqual(self.transport.sent[-1]['in_reply_to'],self.transport.sent[0]['email_message_id'])

    def test_scripted_authorization_request_uses_customer_language(self):
        from reservation_lab.agent import Agent, ScriptedModel
        self.service.deliver(self.message['id'])
        event=self.service.reply(self.conversation['id'],'book it')
        episode=Agent(self.store,self.service.provider,ScriptedModel()).run(self.conversation['id'],event['id'])
        self.assertEqual(episode['state'],'authorization_required')
        contact=next(t['arguments']['message'] for t in self.store.list('traces') if t['name']=='contact_user')
        self.assertIn('Yes, book this reservation.',contact)
        for technical in ('AUTHORIZE','DETAILS','simulated',self.offer['id']): self.assertNotIn(technical,contact)

    def test_booking_outcome_email_is_customer_copy_without_internal_identifiers(self):
        from reservation_lab.agent import Agent, ScriptedModel
        self.service.deliver(self.message['id'])
        event=self.service.reply(self.conversation['id'],'Please reserve this site.',authorize=True,offer_id=self.offer['id'])
        episode=Agent(self.store,self.service.provider,ScriptedModel()).run(self.conversation['id'],event['id'])
        self.assertEqual(episode['state'],'confirmed')
        notice=next(m for m in self.store.list('messages') if m['status']=='queued')
        self.service.deliver(notice['id'])
        body=self.transport.sent[-1]['body']
        self.assertIn('reservation is confirmed',body)
        booking=self.service.provider.bookings()[0]
        for internal in ('Simulated','simulated','attempt',self.offer['id'],booking['id']): self.assertNotIn(internal,body)

    def test_unconfigured_agent_customer_notice_omits_configuration_instructions(self):
        from reservation_lab.agent import Agent
        self.service.deliver(self.message['id'])
        event=self.service.reply(self.conversation['id'],'Please help.')
        episode=Agent(self.store,self.service.provider,None).run(self.conversation['id'],event['id'])
        self.assertEqual(episode['state'],'model_unconfigured')
        notice=next(m for m in self.store.list('messages') if m['status']=='queued')
        self.service.deliver(notice['id'])
        body=self.transport.sent[-1]['body']
        for internal in ('OPENAI_API_KEY','model','episode','tool','trace','simulated'): self.assertNotIn(internal,body)

    def test_fresh_customer_labels_and_conditions_are_not_trimmed_into_consent(self):
        for label in ('Date','Subject','From','Sent'):
            body='Yes, book this reservation.\n'+label+': only if you change it to July 12.'
            with self.subTest(label=label):
                parsed=parse_reply(body,self.offer['id'])
                self.assertFalse(parsed['authorize'])
                self.assertIn('only if',parsed['text'])
        self.assertFalse(parse_reply('Yes, book this reservation.\nOn Friday, the host wrote: only if the dates change.',self.offer['id'])['authorize'])

    def test_merged_reference_thread_cannot_authorize_a_different_reservation(self):
        incoming=self.incoming(body='Yes, book this reservation.')
        other=self.service.create_watch({'location':'Forest','start_date':'2035-07-01','end_date':'2035-07-03',
            'group_size':2,'client':{'email':'rwen6228@gmail.com'}})
        self.service.provider.expose({'location':'Forest','start_date':'2035-07-01','end_date':'2035-07-03'})
        self.service.poll()
        other_conversation=next(c for c in self.store.list('conversations') if c['watch_id']==other['id'])
        other_message=next(m for m in self.store.list('messages') if m['conversation_id']==other_conversation['id'])
        self.service.deliver(other_message['id'])
        other_message=self.store.get('messages',other_message['id'])
        incoming['references'].append(other_message['email_message_id'])
        self.transport.incoming=[incoming]
        self.assertEqual(self.service.receive_emails(),1)
        self.assertEqual(self.store.events()[0]['payload']['conversation_id'],self.conversation['id'])
        self.assertIsNone(self.store.get('conversations',self.conversation['id'])['authorization'])
        self.assertIsNone(self.store.get('conversations',other_conversation['id'])['authorization'])

    def test_direct_parent_version_cannot_be_bypassed_by_newer_reference(self):
        incoming=self.incoming(body='Yes, book this reservation.')
        client=self.store.get('clients',self.watch['client_id'])
        client['version']+=1; client['details']['group_size']=3; self.store.put('clients',client)
        with self.store.transaction() as conn:
            current=self.service._queue_message(conn,self.conversation['id'],'Please confirm the revised details.','revised-client')
        self.service.deliver(current['id'])
        current=self.store.get('messages',current['id'])
        incoming['references'].append(current['email_message_id'])
        self.transport.incoming=[incoming]
        self.assertEqual(self.service.receive_emails(),1)
        self.assertIsNone(self.store.get('conversations',self.conversation['id'])['authorization'])

    def test_friendly_consent_requires_a_unique_direct_parent(self):
        incoming=self.incoming(body='Yes, book this reservation.')
        incoming.pop('in_reply_to')
        self.transport.incoming=[incoming]
        self.assertEqual(self.service.receive_emails(),1)
        self.assertIsNone(self.store.get('conversations',self.conversation['id'])['authorization'])


if __name__=='__main__': unittest.main()


class NetworkBoundaryTests(unittest.TestCase):
    def settings(self):
        return MailSettings.from_env({'MAIL_USER':'yoinker.reservations@gmail.com','MAIL_PASSWORD':'synthetic-app-password'})

    def outbound(self):
        return {'to':'rwen6228@gmail.com','email_message_id':'<out@reservation-lab.local>',
                'subject':'Reservation watch','body':'Synthetic reservation only',
                'in_reply_to':'<old@reservation-lab.local>','references':['<old@reservation-lab.local>']}

    def test_smtp_tls_headers_and_acceptance_are_real_adapter_calls(self):
        with patch('reservation_lab.mail.smtplib.SMTP_SSL') as factory:
            smtp=factory.return_value; smtp.send_message.return_value={}
            result=SMTPIMAPTransport(self.settings()).send(self.outbound())
            self.assertEqual(result,{'status':'smtp_accepted'})
            self.assertEqual(factory.call_args.args,('smtp.gmail.com',465))
            self.assertEqual(factory.call_args.kwargs['timeout'],15)
            message=smtp.send_message.call_args.args[0]
            self.assertEqual(message['From'],'yoinker.reservations@gmail.com')
            self.assertEqual(message['To'],'rwen6228@gmail.com')
            self.assertEqual(message['Message-ID'],'<out@reservation-lab.local>')
            self.assertEqual(message['In-Reply-To'],'<old@reservation-lab.local>')
            smtp.close.assert_called_once()

    def test_pre_submission_failure_and_lost_acceptance_are_different(self):
        with patch('reservation_lab.mail.smtplib.SMTP_SSL') as factory:
            factory.return_value.login.side_effect=OSError('secret user and password')
            with self.assertRaises(DeliveryFailed) as result:
                SMTPIMAPTransport(self.settings()).send(self.outbound())
            self.assertNotIn('secret',str(result.exception))
            factory.return_value.send_message.assert_not_called()
        with patch('reservation_lab.mail.smtplib.SMTP_SSL') as factory:
            factory.return_value.send_message.side_effect=OSError('connection lost')
            with self.assertRaises(DeliveryUnknown): SMTPIMAPTransport(self.settings()).send(self.outbound())

    def test_mail_check_authenticates_without_submitting_or_reading_mail(self):
        with patch('reservation_lab.mail.smtplib.SMTP_SSL') as smtp, patch('reservation_lab.mail.imaplib.IMAP4_SSL') as imap:
            SMTPIMAPTransport(self.settings()).check_connection()
            smtp.return_value.login.assert_called_once()
            imap.return_value.login.assert_called_once()
            smtp.return_value.send_message.assert_not_called()
            imap.return_value.uid.assert_not_called()

    def test_imap_fetches_only_related_plain_body_and_preserves_unread_flags(self):
        from email.message import EmailMessage
        incoming=EmailMessage(); incoming['From']='rwen6228@gmail.com'; incoming['To']='yoinker.reservations@gmail.com'
        incoming['Message-ID']='<reply@gmail.com>'; incoming['In-Reply-To']='<out@reservation-lab.local>'
        thread_refs=['<older@reservation-lab.local>']+[f'<prior-{index}@reservation-lab.local>' for index in range(101)]
        incoming['References']=' '.join(thread_refs)
        incoming.set_content('AUTHORIZE offer-id\nPlease book.')
        raw=incoming.as_bytes()
        unrelated=b'From: other@example.test\r\nMessage-ID: <unrelated>\r\n\r\n'
        echo=b'From: yoinker.reservations@gmail.com\r\nIn-Reply-To: <out@reservation-lab.local>\r\nX-Reservation-Lab: outbound\r\n\r\n'
        with patch('reservation_lab.mail.imaplib.IMAP4_SSL') as factory:
            imap=factory.return_value; imap.select.return_value=('OK',[b'3'])
            imap.response.side_effect=lambda name: ('OK',[b'42' if name=='UIDVALIDITY' else b'4'])
            def uid(command,*args):
                if command=='search': return 'OK',[b'1 2 3']
                number,query=args
                if query=='(BODY.PEEK[]<0.262145>)': return 'OK',[(b'2 BODY[]',raw)]
                self.assertIn('HEADER.FIELDS',query)
                self.assertIn('<0.8192>',query)
                content={b'1':unrelated,b'2':raw.split(b'\n\n')[0]+b'\n\n',b'3':echo}[number]
                return 'OK',[(b'1 (BODY[HEADER] {200}',content), b' RFC822.SIZE 200)']
            imap.uid.side_effect=uid
            transport=SMTPIMAPTransport(self.settings())
            # Existing app outbound IDs prevent first-success bootstrap from
            # skipping a reply that arrived while IMAP had been unavailable.
            records=transport.receive(cursor=None,known_message_ids=['<out@reservation-lab.local>'])
            self.assertEqual(len(records),3)
            related=next(r for r in records if not r['ignored'])
            self.assertEqual(related['body'].strip(),'AUTHORIZE offer-id\nPlease book.')
            self.assertEqual(related['source_id'],'42:2')
            self.assertEqual(related['sender'],'rwen6228@gmail.com')
            self.assertEqual(related['in_reply_to'],['<out@reservation-lab.local>'])
            self.assertEqual(related['references'],thread_refs)
            full=[c for c in imap.uid.call_args_list if c.args[0]=='fetch' and c.args[-1]=='(BODY.PEEK[]<0.262145>)']
            self.assertEqual(len(full),1)
            self.assertTrue(imap.select.call_args.kwargs['readonly'])
            bootstrap=transport.receive(cursor=None,known_message_ids=[])
            self.assertTrue(bootstrap[0]['initialization'])
            self.assertEqual(bootstrap[0]['uid'],3)

    def test_uid_search_windows_and_empty_gaps_advance_with_bounded_requests(self):
        with patch('reservation_lab.mail.imaplib.IMAP4_SSL') as factory:
            imap=factory.return_value; imap.select.return_value=('OK',[b'0'])
            imap.response.side_effect=lambda name: ('OK',[b'42' if name=='UIDVALIDITY' else b'999999999'])
            imap.uid.return_value=('OK',[b''])
            transport=SMTPIMAPTransport(self.settings())
            records=transport.receive(cursor={'uid_validity':'42','last_uid':0},known_message_ids=['<out@reservation-lab.local>'])
            imap.uid.assert_called_once_with('search',None,'UID','1:1000')
            self.assertEqual(records[0]['uid'],1000)
            imap.uid.reset_mock()
            transport.receive(cursor={'uid_validity':'42','last_uid':1000},known_message_ids=['<out@reservation-lab.local>'])
            imap.uid.assert_called_once_with('search',None,'UID','1001:2000')
