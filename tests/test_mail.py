from workflow_support import poll_and_notify, create_watch_and_prepare, reply_traces, prepare_initial_events
"""Offline transport boundary tests. No SMTP/IMAP connections are made."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from reservation_lab.mail import (MailSettings, SMTPIMAPTransport, SimulatedMailTransport,
    DeliveryFailed, DeliveryUnknown, load_dotenv)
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
        self.watch=create_watch_and_prepare(self.service,{'location':'Lake','start_date':'2035-07-01','end_date':'2035-07-03',
            'group_size':2,'vehicle_type':'car','vehicle_length':4,'client':{'name':'Ada','email':'rwen6228@gmail.com','payment_reference':'test_ok'}})
        self.offer=self.service.provider.expose({'location':'Lake','start_date':'2035-07-01','end_date':'2035-07-03'})
        poll_and_notify(self.service)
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
        self.assertEqual(self.transport.sent[0]['subject'],'Reservation at Lake — request 1')
        self.assertEqual(self.transport.sent[0]['body'],'Lake\nJuly 1, 2035 – July 3, 2035\n')
        for technical in ('AUTHORIZE','DETAILS','simulated','Reservation Lab',self.offer['id']):
            self.assertNotIn(technical,self.transport.sent[0]['body'])
        self.assertEqual(self.transport.sent[0]['to'],'rwen6228@gmail.com')
        self.assertTrue(any(l['kind']=='email_sent' for l in self.store.logs()))

    def test_each_opening_starts_a_separate_email_chain(self):
        self.service.deliver(self.message['id'])
        self.service.provider.expose({'location':'Lake','start_date':'2035-07-01','end_date':'2035-07-03'})
        self.assertEqual(poll_and_notify(self.service),1)
        other=next(m for m in self.store.list('messages') if m['conversation_id']!=self.conversation['id'])
        self.service.deliver(other['id'])
        first, second=self.transport.sent
        self.assertNotEqual(first['subject'],second['subject'])
        self.assertNotEqual(first['email_message_id'],second['email_message_id'])
        for message in (first, second):
            self.assertFalse(message.get('in_reply_to'))
            self.assertFalse(message.get('references'))
        self.assertEqual(poll_and_notify(self.service),0)

    def test_follow_up_replies_to_user_within_its_opening_chain(self):
        incoming=self.incoming(subject='Re: '+self.store.get('messages',self.message['id'])['subject'])
        self.transport.incoming=[incoming]
        self.assertEqual(self.service.receive_emails(),1)
        self.service.provider.expose({'location':'Lake','start_date':'2035-07-01','end_date':'2035-07-03'})
        poll_and_notify(self.service)
        other=next(m for m in self.store.list('messages') if m['conversation_id']!=self.conversation['id'])
        self.service.deliver(other['id'])
        with self.store.transaction() as conn:
            followup=self.service._queue_message(conn,self.conversation['id'],'What time will you arrive?','arrival-question')
        self.service.deliver(followup['id'])
        first, second, reply=self.transport.sent
        self.assertEqual(reply['subject'],first['subject'])
        self.assertEqual(reply['in_reply_to'],incoming['message_id'])
        self.assertEqual(reply['references'],[first['email_message_id'],incoming['message_id']])
        self.assertNotIn(second['email_message_id'],reply['references'])

    def test_existing_email_chain_keeps_its_original_subject(self):
        self.service.deliver(self.message['id'])
        conversation=self.store.get('conversations',self.conversation['id'])
        conversation.pop('email_subject',None)
        self.store.put('conversations',conversation)
        original=self.store.get('messages',self.message['id'])
        original.update(subject='Reservation at Lake',sent_subject='Reservation at Lake')
        self.store.put('messages',original)
        with self.store.transaction() as conn:
            followup=self.service._queue_message(conn,conversation['id'],'Please confirm.','legacy-followup')
        self.service.deliver(followup['id'])
        self.assertEqual(self.transport.sent[-1]['subject'],'Reservation at Lake')
        self.assertEqual(self.transport.sent[-1]['in_reply_to'],original['email_message_id'])

    def test_opening_subject_and_message_id_survive_a_failed_send(self):
        self.transport.failure=DeliveryFailed('not submitted')
        with self.assertRaises(RuntimeError): self.service.deliver(self.message['id'])
        self.transport.failure=None
        self.service.deliver(self.message['id'])
        first, retry=self.transport.sent
        self.assertEqual(first['subject'],retry['subject'])
        self.assertEqual(first['email_message_id'],retry['email_message_id'])
        self.assertFalse(retry.get('in_reply_to'))
        self.assertFalse(retry.get('references'))

    def test_queued_opening_from_before_upgrade_starts_a_fresh_chain(self):
        conversation=self.store.get('conversations',self.conversation['id'])
        conversation.pop('email_subject',None)
        self.store.put('conversations',conversation)
        message=dict(self.message,subject='Reservation at Lake',
                     in_reply_to='<old-opening@example.test>',references=['<old-opening@example.test>'])
        self.store.put('messages',message)
        self.service.deliver(message['id'])
        sent=self.transport.sent[0]
        self.assertEqual(sent['subject'],'Reservation at Lake — request 1')
        self.assertFalse(sent.get('in_reply_to'))
        self.assertFalse(sent.get('references'))

    def test_new_openings_have_no_reply_headers_in_smtp_messages(self):
        settings=MailSettings.from_env({'MAIL_USER':'app@example.test','MAIL_PASSWORD':'synthetic'})
        self.service.mail_transport=SMTPIMAPTransport(settings)
        self.service.provider.expose({'location':'Lake','start_date':'2035-07-01','end_date':'2035-07-03'})
        poll_and_notify(self.service)
        with patch('reservation_lab.mail.smtplib.SMTP_SSL') as factory:
            factory.return_value.send_message.return_value={}
            for message in self.store.list('messages'):
                self.service.deliver(message['id'])
            emails=[call.args[0] for call in factory.return_value.send_message.call_args_list]
        self.assertEqual(len(emails),2)
        self.assertNotEqual(emails[0]['Subject'],emails[1]['Subject'])
        for email in emails:
            self.assertIsNone(email['In-Reply-To'])
            self.assertIsNone(email['References'])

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
              'body':'Please reserve this site. My phone is +1 555 010 0123.\n\nOn Tuesday the app wrote:\n> Lake July 1–3.'}
        data.update(updates); return data

    def test_correlated_real_reply_is_raw_atomic_and_deduplicated(self):
        incoming=self.incoming()
        self.transport.incoming=[incoming]
        self.assertEqual(self.service.receive_emails(),1)
        self.assertEqual(self.service.receive_emails(),0)
        self.assertEqual(len([e for e in self.store.events() if e["payload"].get("trigger")=="email_received"]),1)
        messages=[m for m in self.store.list('messages') if m['direction']=='inbound']
        self.assertEqual(len(messages),1)
        self.assertEqual(messages[0]['body'],incoming['body'])
        self.assertEqual(messages[0]['sender'],'rwen6228@gmail.com')
        self.assertEqual(messages[0]['email_message_id'],incoming['message_id'])
        self.assertTrue(messages[0]['booking_eligible'])
        self.assertNotIn('phone',self.store.get('clients',self.watch['client_id'])['details'])
        self.assertNotIn('authorization',self.store.get('conversations',self.conversation['id']))
        self.assertEqual(self.store.get('mail_cursors','test-mailbox')['last_uid'],23)

    def test_wrong_sender_unrelated_echo_and_duplicate_message_id_are_ignored(self):
        original=self.incoming()
        self.transport.incoming=[dict(original,sender='attacker@example.test')]
        self.assertEqual(self.service.receive_emails(),0)
        self.assertFalse([e for e in self.store.events() if e["payload"].get("trigger")=="email_received"])
        self.transport.incoming=[dict(original,source_id='1:24',uid=24,references=['<unrelated>'],in_reply_to=['<unrelated>'])]
        self.assertEqual(self.service.receive_emails(),0)
        self.transport.incoming=[dict(original,source_id='1:25',uid=25)]
        self.assertEqual(self.service.receive_emails(),1)
        self.transport.incoming=[dict(original,source_id='1:26',uid=26)]
        self.assertEqual(self.service.receive_emails(),0)
        self.assertEqual(len([e for e in self.store.events() if e["payload"].get("trigger")=="email_received"]),1)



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
        self.assertFalse([e for e in self.store.events() if e["payload"].get("trigger")=="email_received"])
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
        self.assertFalse([e for e in self.store.events() if e["payload"].get("trigger")=="email_received"])
        self.assertFalse(self.store.list('mail_receipts'))
        self.assertIsNone(self.store.get('mail_cursors','test-mailbox'))
        self.assertEqual(self.service.receive_emails(),1)
        self.assertEqual(len([e for e in self.store.events() if e["payload"].get("trigger")=="email_received"]),1)

    def test_watch_recipient_is_independent_of_application_mailbox(self):
        client=self.store.get('clients',self.watch['client_id'])
        client['details']['email']='another-user@example.test'; self.store.put('clients',client)
        self.service.deliver(self.message['id'])
        self.assertEqual(self.transport.sent[0]['to'],'another-user@example.test')
        message=self.store.get('messages',self.message['id'])
        self.transport.incoming=[{'source_id':'1:30','uid_validity':'1','uid':30,'message_id':'<another-reply>',
            'references':[message['email_message_id']],'sender':'another-user@example.test','body':'Please wait.'}]
        self.assertEqual(self.service.receive_emails(),1)

    def test_any_newer_raw_reply_supersedes_pending_decision(self):
        from reservation_lab.agent import Agent
        from reservation_lab.scripted import ScriptedModel
        incoming=self.incoming(body='Please wait\nDETAILS {bad}\n> Old quoted text')
        prior=self.service.reply(self.conversation['id'],'Book this offer.')
        service=self.service; transport=self.transport
        class NewReply(ScriptedModel):
            def respond(self,context,history,tools):
                response=super().respond(context,history,tools)
                if response['calls'][0]['name']=='make_booking':
                    transport.incoming=[incoming]; service.receive_emails()
                return response
        episode=Agent(self.store,self.service.provider,NewReply(authorize=True)).run(self.conversation['id'],prior['id'])
        self.assertEqual(episode['state'],'superseded')
        latest=self.store.get('messages',self.store.get('conversations',self.conversation['id'])['latest_inbound_id'])
        self.assertEqual(latest['body'],incoming['body'])
        self.assertFalse(self.store.list('attempts'))


    def test_snapshot_reports_actual_daemon_mode_and_heartbeat_separately(self):
        Worker(Service(self.store,mail_transport=SimulatedMailTransport()))
        status=self.service.snapshot()['mail']
        self.assertEqual(status['configured_mode'],'real')
        self.assertEqual(status['daemon_mode'],'simulated')
        self.assertTrue(status['daemon_fresh'])
        self.assertEqual(status['daemon_model_kind'],'unconfigured')
        from reservation_lab.scripted import ScriptedModel
        Worker(self.service,model=ScriptedModel())
        self.assertEqual(self.service.snapshot()['mail']['daemon_model_kind'],'scripted_offline')
        self.store.clock=lambda:2000
        self.assertFalse(self.service.snapshot()['mail']['daemon_fresh'])


    def test_message_id_replay_cannot_supersede_newer_raw_reply(self):
        incoming=self.incoming(body='Please wait\nDETAILS {bad}')
        self.transport.incoming=[incoming]
        self.assertEqual(self.service.receive_emails(),1)
        later=dict(incoming,source_id='1:24',uid=24,message_id='<new-valid-reply>',body='Please reserve it')
        self.transport.incoming=[later]
        self.assertEqual(self.service.receive_emails(),1)
        before=self.store.get('conversations',self.conversation['id'])
        self.transport.incoming=[dict(incoming,source_id='2:40',uid_validity='2',uid=40)]
        self.assertEqual(self.service.receive_emails(),0)
        after=self.store.get('conversations',self.conversation['id'])
        self.assertEqual(after['latest_inbound_id'],before['latest_inbound_id'])
        self.assertEqual(after['inbound_revision'],before['inbound_revision'])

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
        self.assertEqual(entry['email']['to'],'rwen6228@gmail.com')
        self.assertEqual(entry['email']['subject'],transport.sent[0]['subject'])
        self.assertEqual(entry['email']['body'],transport.sent[0]['body'])
        self.assertEqual(entry['email']['direction'],'outbound')
        self.assertIn('Accepted by mail server',entry['email']['status'])

    def test_received_and_historical_event_link_show_the_exact_matching_reply(self):
        self.service.deliver(self.message['id'])
        incoming=self.incoming(body='Please wait.\n> quoted text',subject='Re: Lake visit')
        self.transport.incoming=[incoming]
        self.assertEqual(self.service.receive_emails(),1)
        entry=next(e for e in self.service.snapshot()['daemon_logs'] if e['kind']=='email_received')
        self.assertIn('fetched from mailbox',entry['message'])
        self.assertEqual(entry['email']['body'],incoming['body'])
        self.assertEqual(entry['email']['subject'],'Re: Lake visit')
        self.assertEqual(entry['email']['from'],'rwen6228@gmail.com')
        # Older persisted logs have an event link but no direct message ID.
        old=self.store.get('daemon_logs',entry['id']); old['details'].pop('message_id')
        old['message']='Received email reply; agent event queued'
        self.store.put('daemon_logs',old)
        self.service.reply(self.conversation['id'],'Different later message')
        old_view=next(e for e in self.service.snapshot()['daemon_logs'] if e['id']==entry['id'])
        self.assertEqual(old_view['email']['body'],incoming['body'])
        self.assertIn('fetched from mailbox',old_view['message'])
        self.assertNotIn('body',old['details'])

    def test_unlinked_received_log_does_not_invent_agent_queue_or_contents(self):
        self.store.log('email_received','Received email reply with invalid content',{'reason_code':'invalid_content'})
        row=next(e for e in self.service.snapshot()['daemon_logs'] if e['kind']=='email_received')
        self.assertEqual(row['message'],'Incoming email fetched from mailbox')
        self.assertNotIn('email',row)

    def test_reply_subject_rejects_header_injection(self):
        self.service.deliver(self.message['id'])
        for subject in ('Subject\nBcc: another@example.test', 'x'*513, 5):
            with self.subTest(subject=subject), self.assertRaises(ValueError):
                self.service.reply(self.conversation['id'],'Wait',subject=subject)

    def test_log_omits_email_content_when_no_sent_snapshot_exists(self):
        message={'id':'no-snapshot','direction':'outbound','conversation_id':self.conversation['id'],
                'status':'sent','body':'An unsent draft is not proof of what was sent.','to':'historic@example.test'}
        self.store.put('messages',message)
        self.store.log('email_sent','Historical send',{'message_id':message['id']})
        entry=next(log for log in self.service.snapshot()['daemon_logs'] if log['kind']=='email_sent')
        self.assertNotIn('email',entry)



    def test_follow_up_payload_does_not_add_commands_or_simulation_boilerplate(self):
        self.service.deliver(self.message['id'])
        with self.store.transaction() as conn:
            followup=self.service._queue_message(conn,self.conversation['id'],'Please tell me your arrival time.','customer-question')
        self.service.deliver(followup['id'])
        self.assertEqual(self.transport.sent[-1]['body'],'Please tell me your arrival time.\n')
        self.assertEqual(self.transport.sent[-1]['subject'],self.transport.sent[0]['subject'])
        self.assertEqual(self.transport.sent[-1]['in_reply_to'],self.transport.sent[0]['email_message_id'])

    def test_scripted_authorization_request_uses_customer_language(self):
        from reservation_lab.agent import Agent
        from reservation_lab.scripted import ScriptedModel
        self.service.deliver(self.message['id'])
        event=self.service.reply(self.conversation['id'],'book it')
        episode=Agent(self.store,self.service.provider,ScriptedModel()).run(self.conversation['id'],event['id'])
        self.assertEqual(episode['state'],'waiting_for_user')
        contact=next(t['arguments']['message'] for t in reply_traces(self.store) if t['name']=='contact_user')
        self.assertIn('Please confirm whether',contact)
        for technical in ('AUTHORIZE','DETAILS','simulated',self.offer['id']): self.assertNotIn(technical,contact)

    def test_booking_outcome_email_is_customer_copy_without_internal_identifiers(self):
        from reservation_lab.agent import Agent
        from reservation_lab.scripted import ScriptedModel
        self.service.deliver(self.message['id'])
        event=self.service.reply(self.conversation['id'],'Please reserve this site.')
        episode=Agent(self.store,self.service.provider,ScriptedModel(authorize=True)).run(self.conversation['id'],event['id'])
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
        self.assertFalse(any(m['status']=='queued' for m in self.store.list('messages')))


    def test_merged_reference_thread_cannot_authorize_a_different_reservation(self):
        incoming=self.incoming(body='Yes, book this reservation.')
        other=create_watch_and_prepare(self.service,{'location':'Forest','start_date':'2035-07-01','end_date':'2035-07-03',
            'group_size':2,'client':{'email':'rwen6228@gmail.com'}})
        self.service.provider.expose({'location':'Forest','start_date':'2035-07-01','end_date':'2035-07-03'})
        poll_and_notify(self.service)
        other_conversation=next(c for c in self.store.list('conversations') if c['watch_id']==other['id'])
        other_message=next(m for m in self.store.list('messages') if m['conversation_id']==other_conversation['id'])
        self.service.deliver(other_message['id'])
        other_message=self.store.get('messages',other_message['id'])
        incoming['references'].append(other_message['email_message_id'])
        self.transport.incoming=[incoming]
        self.assertEqual(self.service.receive_emails(),1)
        self.assertEqual(self.store.events()[0]['payload']['conversation_id'],self.conversation['id'])
        inbound=next(m for m in self.store.list('messages') if m['direction']=='inbound')
        self.assertFalse(inbound['booking_eligible'])


    def test_weak_thread_correlation_reaches_agent_but_is_ineligible_for_booking(self):
        incoming=self.incoming(body='Please reserve this site')
        incoming.pop('in_reply_to')
        self.transport.incoming=[incoming]
        self.assertEqual(self.service.receive_emails(),1)
        inbound=next(m for m in self.store.list('messages') if m['direction']=='inbound')
        self.assertFalse(inbound['booking_eligible'])


    def test_real_imap_invalid_decoded_body_supersedes_old_booking_decision(self):
        from email.message import EmailMessage
        from reservation_lab.agent import Agent
        from reservation_lab.scripted import ScriptedModel
        outgoing=self.incoming()
        event=self.service.reply(self.conversation['id'],'Please book this site')
        mail=EmailMessage(); mail['From']='rwen6228@gmail.com'; mail['To']='yoinker.reservations@gmail.com'
        mail['Message-ID']='<unsafe-reply@example.test>'; mail['In-Reply-To']=outgoing['in_reply_to'][0]
        mail.set_content('Stop before booking.\x00')
        raw=mail.as_bytes(); headers=raw.split(b'\n\n')[0]+b'\n\n'
        with patch('reservation_lab.mail.imaplib.IMAP4_SSL') as factory:
            imap=factory.return_value; imap.select.return_value=('OK',[b'1'])
            imap.response.side_effect=lambda name: ('OK',[b'1' if name=='UIDVALIDITY' else b'24'])
            def uid(command,*args):
                if command=='search': return 'OK',[b'23']
                if 'HEADER.FIELDS' in args[-1]: return 'OK',[(b'23 (BODY[HEADER]',headers),b' RFC822.SIZE 500)']
                return 'OK',[(b'23 BODY[]',raw)]
            imap.uid.side_effect=uid
            records=SMTPIMAPTransport(MailSettings.from_env({'MAIL_USER':'app@example.test','MAIL_PASSWORD':'test'})).receive(
                cursor={'uid_validity':'1','last_uid':22},known_message_ids=[outgoing['in_reply_to'][0]])
        self.assertFalse(records[0]['ignored'])
        self.assertIn('\x00',records[0]['body'])
        service=self.service; transport=self.transport
        class IncomingAtBooking(ScriptedModel):
            def respond(self,context,history,tools):
                response=super().respond(context,history,tools)
                if response['calls'][0]['name']=='make_booking':
                    transport.incoming=records; service.receive_emails()
                return response
        episode=Agent(self.store,self.service.provider,IncomingAtBooking(authorize=True)).run(self.conversation['id'],event['id'])
        self.assertEqual(episode['state'],'superseded')
        latest=self.store.get('messages',self.store.get('conversations',self.conversation['id'])['latest_inbound_id'])
        self.assertFalse(latest['booking_eligible'])
        self.assertIn('failed input validation',latest['body'])
        self.assertNotIn('\x00',latest['body'])
        self.assertFalse(self.store.list('attempts'))
        before=self.store.get('conversations',self.conversation['id'])['inbound_revision']
        self.assertEqual(self.service.receive_emails(),0)
        self.assertEqual(self.store.get('conversations',self.conversation['id'])['inbound_revision'],before)

    def test_ingestion_rejects_invalid_provenance_input(self):
        self.service.deliver(self.message['id'])
        for metadata in ({'email_message_id':'bad\nheader'}, {'source_id':'x'*201},
                         {'references':'not an array'}, {'in_reply_to':[False]}, {'transport':'smtp-ish'}):
            with self.subTest(metadata=metadata),self.assertRaises(ValueError):
                self.service.reply(self.conversation['id'],'Hello',**metadata)
        self.assertFalse([e for e in self.store.events() if e["payload"].get("trigger")=="email_received"])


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
        incoming['Subject']='Re: Lake date <b>visit</b>'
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
            self.assertEqual(related['subject'],'Re: Lake date <b>visit</b>')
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

    def test_oversized_related_email_keeps_routing_without_downloading_body(self):
        header=b'From: rwen6228@gmail.com\r\nMessage-ID: <oversize>\r\nIn-Reply-To: <out@reservation-lab.local>\r\n\r\n'
        with patch('reservation_lab.mail.imaplib.IMAP4_SSL') as factory:
            imap=factory.return_value; imap.select.return_value=('OK',[b'1'])
            imap.response.side_effect=lambda name: ('OK',[b'42' if name=='UIDVALIDITY' else b'2'])
            imap.uid.side_effect=lambda command,*args: ('OK',[b'1']) if command=='search' else ('OK',[(b'1 BODY[HEADER]',header),b' RFC822.SIZE 900000)'])
            records=SMTPIMAPTransport(self.settings()).receive(cursor={'uid_validity':'42','last_uid':0},known_message_ids=['<out@reservation-lab.local>'])
        self.assertFalse(records[0]['ignored'])
        self.assertTrue(records[0]['invalid_content'])
        self.assertIsNone(records[0]['body'])
        self.assertEqual(records[0]['sender'],'rwen6228@gmail.com')
        self.assertEqual(len([call for call in imap.uid.call_args_list if call.args[0]=='fetch']),1)
