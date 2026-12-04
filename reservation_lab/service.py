"""Application operations shared by the HTTP process and durable worker.

No model participates in watch polling, email delivery or reply persistence.
"""
from __future__ import annotations

from datetime import date
import hashlib
import uuid

from .domain import clean_text, validate_client, validate_watch
from .provider import FakeReservationClient
from .mail import DeliveryFailed, DeliveryUnknown, MailUnavailable
from .validators import validate_user_details, user_details_message


TABLES = ('watches', 'offers', 'clients', 'conversations', 'messages', 'attempts', 'traces', 'episodes')
RECOVERABLE = {'budget_exhausted', 'model_error', 'model_unconfigured', 'stopped'}
EMAIL_LOG_KINDS = {'email_queued','email_received','email_processing_started',
                   'email_processing_completed','email_sent','email_delivery_failed','email_delivery_unknown'}
PROCESSING_OUTCOMES = {
    'confirmed':'reservation confirmed', 'outcome_unknown':'reservation outcome uncertain',
    'waiting_for_user':'waiting for user reply', 'waiting_information':'waiting for information',
    'model_unconfigured':'paused because no AI model is configured', 'model_error':'paused after an AI model error',
    'budget_exhausted':'paused at the tool-call limit', 'watch_deleted':'stopped because the watch was deleted',
    'superseded':'stopped because a newer reply arrived', 'closed_other_offer':'stopped because another reservation is confirmed or uncertain',
    'unavailable':'opening unavailable', 'incompatible':'request incompatible with opening',
    'payment_failed':'payment failed', 'failed':'processing failed', 'stopped':'stopped for review',
}


def new_id():
    return uuid.uuid4().hex


def reservation_summary(watch):
    """Customer notification containing only the location and readable dates."""
    def readable(value):
        day=date.fromisoformat(value)
        return f"{day.strftime('%B')} {day.day}, {day.year}"
    location=' '.join(watch['location'].split())
    return location+'\n'+readable(watch['start_date'])+' – '+readable(watch['end_date'])


class Service:
    """Mutate application state using a Store and a ReservationClient provider."""

    def __init__(self, store, provider=None, mail_transport=None):
        self.store = store
        self.provider = provider if provider is not None else FakeReservationClient(store)
        self.mail_transport = mail_transport

    def create_watch(self, data: dict, *, user_id=None) -> dict:
        """Create a validated watch and independent client record atomically.

        ``data`` follows domain.validate_watch: location, ISO start/end dates,
        group_size (1..20), vehicle_type, vehicle_length (0..60), optional
        preferences and client details. Unknown and malformed values are rejected.
        ``user_id`` optionally identifies a saved account. Account-owned watches
        also check registered name/email/payment and queue a profile reminder
        when incomplete; the watch remains active. Unowned local fixtures skip
        registration checks. The returned ``user_validation`` is a creation-time
        result, not permission to skip validation on later replies or bookings.
        """
        validated = validate_watch(data)
        client = {'id': new_id(), 'version': 1, 'details': validated.pop('client', {})}
        for field in ('group_size', 'vehicle_type', 'vehicle_length'):
            client['details'][field] = validated[field]
        watch = dict(validated, id=new_id(), client_id=client['id'], state='active', created_at=self.store.clock())
        if user_id is not None:
            watch['user_id'] = user_id
        with self.store.transaction() as conn:
            if user_id is not None:
                watch['user_validation'] = self.validate_user_details(user_id, conn)
                if watch['user_validation']['reason_code'] == 'user_not_found':
                    raise ValueError('Unknown registered user')
                watch['user_id'] = watch['user_validation']['user_id']
            self.store.put('clients', client, conn)
            self.store.put('watches', watch, conn)
            if user_id is not None and not watch['user_validation']['valid']:
                self._queue_user_details_reminder(conn, watch, watch['user_validation'])
            self.store.log('watch_created', 'Reservation watch created', {'watch_id':watch['id'],'location':watch['location']}, conn, key='watch:'+watch['id'])
        return watch

    def validate_user_details(self, user_id, conn=None):
        """Check registered name, email and saved payment method by account ID."""
        return validate_user_details(self.store, user_id, conn)

    def _queue_user_details_reminder(self, conn, watch, validation):
        # This notice precedes any opening, so it has no reservation conversation.
        # Only an actual saved account email may be the recipient.
        if 'email' in validation['missing_fields']:
            return
        user = self.store.get('accounts', watch['user_id'], conn)
        message = {'id':new_id(), 'conversation_id':None, 'watch_id':watch['id'],
                   'kind':'user_details_reminder', 'direction':'outbound',
                   'to':user['email'], 'sender':self._mailbox(conn),
                   'subject':'Complete your reservation profile',
                   'body':'Your watch is saved. '+user_details_message(validation),
                   'status':'queued', 'created_at':self.store.clock(),
                   'dedupe_key':'user-details:'+watch['id'],
                   'email_message_id':'<'+new_id()+'@reservation-lab.local>'}
        self.store.put('messages', message, conn)
        self.store.enqueue('deliver_message', {'message_id':message['id']}, message['dedupe_key'], conn)
        self.store.log('email_queued','Profile details reminder queued',
                       {'message_id':message['id'],'watch_id':watch['id']},conn,key='email-queued:'+message['id'])

    def delete_watch(self, watch_id: str) -> dict:
        """Stop a watch and cancel unsent email, preserving booking/history records.

        ``watch_id`` is an existing nonempty string (<=128 characters).
        Repeated deletion is harmless. Email already submitted to SMTP or a
        provider booking cannot be undone; this stops future queued actions.
        """
        watch_id=clean_text(watch_id,'watch_id',128)
        if not watch_id: raise ValueError('watch_id is required')
        with self.store.transaction() as conn:
            watch=self.store.get('watches',watch_id,conn)
            if not watch: raise ValueError('Unknown watch')
            if watch['state']=='deleted': return watch
            watch.update(state='deleted',deleted_at=self.store.clock())
            self.store.put('watches',watch,conn)
            conversations={c['id'] for c in self.store.list('conversations',conn) if c['watch_id']==watch_id}
            for message in self.store.list('messages',conn):
                if (message.get('conversation_id') in conversations or message.get('watch_id')==watch_id) and message.get('direction')=='outbound' and message.get('status')=='queued':
                    message.update(status='cancelled',cancelled_at=self.store.clock())
                    self.store.put('messages',message,conn)
            self.store.log('watch_deleted','Reservation watch deleted; pending email cancelled',{'watch_id':watch_id},conn,key='watch-deleted:'+watch_id)
            return watch

    def _mailbox(self, conn=None):
        settings = getattr(self.mail_transport, 'settings', None)
        return getattr(settings, 'mail_from', '') or (self.store.get('app_meta','daemon_runtime',conn) or {}).get('mail_from','')

    def _conversation_subject(self, conn, conversation):
        """Keep one subject per opening, retaining subjects of existing chains."""
        if conversation.get('email_subject'):
            return conversation['email_subject']
        sent = [m for m in self.store.list('messages', conn)
                if m.get('conversation_id') == conversation['id'] and m['direction'] == 'outbound'
                and m['status'] in {'sent', 'delivered', 'sending', 'delivery_unknown'}]
        if sent:
            subject = sent[0].get('sent_subject') or sent[0]['subject']
        else:
            conversations = self.store.list('conversations', conn)
            number = next(i for i, c in enumerate(conversations, 1) if c['id'] == conversation['id'])
            watch = self.store.get('watches', conversation['watch_id'], conn)
            location = ' '.join(watch['location'].split())[:140]
            subject = f'Reservation at {location} — opening {number}'
        conversation['email_subject'] = subject
        self.store.put('conversations', conversation, conn)
        return subject

    def _queue_message(self, conn, conversation_id, body, key):
        # Stable key also protects message insertion on repeated worker delivery.
        for existing in self.store.list('messages', conn):
            if existing.get('dedupe_key') == key:
                return existing
        conversation=self.store.get('conversations',conversation_id,conn)
        watch=self.store.get('watches',conversation['watch_id'],conn)
        client=self.store.get('clients',conversation['client_id'],conn)
        message = {'id': new_id(), 'conversation_id': conversation_id, 'direction': 'outbound',
                   'to':client['details'].get('email',''), 'sender':self._mailbox(conn),
                   'subject':self._conversation_subject(conn, conversation),
                   'body': body, 'status': 'queued', 'created_at': self.store.clock(), 'dedupe_key': key,
                   'email_message_id': '<'+new_id()+'@reservation-lab.local>'}
        self.store.put('messages', message, conn)
        self.store.enqueue('deliver_message', {'message_id': message['id']}, 'deliver:'+key, conn)
        self.store.log('email_queued','Outgoing email queued; waiting to be sent',{'message_id':message['id'],'conversation_id':conversation_id},conn,key='email-queued:'+message['id'])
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
                                    'created_at': self.store.clock()}
                    self.store.put('conversations', conversation, conn)
                    self._queue_message(conn, conversation['id'],
                        reservation_summary(watch),
                        'opening:'+watch['id']+':'+offer['id'])
                    self.store.log('opening_detected','Opening detected by poller; notification queued',{'watch_id':watch['id'],'offer_id':offer['id'],'conversation_id':conversation['id']},conn,key='detected:'+watch['id']+':'+offer['id'])
                    count += 1
        return count

    @property
    def mail_status(self):
        """Safe transport configuration for /home and /log; never credentials."""
        return self.mail_transport.status if self.mail_transport else {
            'mode':'unconfigured','configured':False,
            'reason':'Email is unconfigured. Messages remain queued until the application mailbox is configured.'}

    def deliver(self, message_id: str) -> None:
        """Send an outbox message once, preserving uncertainty across restarts.

        Real success means SMTP acceptance (status sent), not proven recipient
        delivery. Explicit offline simulation uses delivered/transport=simulated.
        Interrupted sending and unknown SMTP responses block automatic retry.
        """
        message_id = clean_text(message_id, 'message_id', 128)
        if not message_id: raise ValueError('message_id is required')
        existing=self.store.get('messages',message_id)
        if existing and existing.get('status')=='queued' and (not self.mail_transport or not self.mail_status['configured']):
            self.store.log('mail_unconfigured','Email is not configured; outgoing mail remains queued',key='mail-unconfigured')
            raise MailUnavailable('Email is unconfigured; outgoing message is still queued')
        with self.store.transaction() as conn:
            message = self.store.get('messages', message_id, conn)
            if not message or message['direction'] != 'outbound':
                raise ValueError('Unknown outbound message')
            if message['status'] == 'sending':
                message.update(status='delivery_unknown', delivery_reason='interrupted_send')
                self.store.put('messages',message,conn)
                self.store.log('email_delivery_unknown','Interrupted email send; review before retrying',{'message_id':message_id},conn,key='email-unknown:'+message_id)
                return
            if message['status'] != 'queued': return
            if message.get('kind') == 'user_details_reminder':
                reminder_watch = self.store.get('watches',message['watch_id'],conn)
                readiness = self.validate_user_details(reminder_watch['user_id'],conn)
                if readiness['valid'] or readiness['reason_code']=='user_not_found' or 'email' in readiness['missing_fields']:
                    message.update(status='cancelled',cancelled_at=self.store.clock())
                    self.store.put('messages',message,conn)
                    return
                message['body'] = 'Your watch is saved. '+user_details_message(readiness)
            conversation=self.store.get('conversations',message['conversation_id'],conn) if message.get('conversation_id') else None
            watch=self.store.get('watches',conversation['watch_id'] if conversation else message['watch_id'],conn)
            if watch['state']=='deleted':
                message.update(status='cancelled',cancelled_at=self.store.clock())
                self.store.put('messages',message,conn)
                return
            client=self.store.get('clients',watch['client_id'],conn)
            user=self.store.get('accounts',watch['user_id'],conn) if not conversation and watch.get('user_id') else None
            recipient=user.get('email','') if user else client['details'].get('email','')
            if not recipient: raise ValueError('Watch email is required for delivery')
            prior=[m for m in self.store.list('messages',conn) if conversation and m['conversation_id']==conversation['id']
                   and m['id']!=message_id and m.get('email_message_id') and m['status'] in {'sent','delivered','received'}]
            subject=self._conversation_subject(conn, conversation) if conversation else message['subject']
            message.pop('in_reply_to', None)
            message.pop('references', None)
            message.update(status='sending',to=recipient,sender=self._mailbox(conn),transport=self.mail_status['mode'],send_started_at=self.store.clock())
            if prior:
                message['in_reply_to']=prior[-1]['email_message_id']
                message['references']=[m['email_message_id'] for m in prior][-20:]
            body=message['body']
            body=body.replace('\r\n','\n').replace('\r','\n')
            if not body.endswith('\n'): body+='\n'
            message.update(subject=subject,sent_subject=subject,sent_body=body,client_version=client['version'])
            self.store.put('messages',message,conn)
            outgoing=dict(message,subject=subject,body=body)
        try:
            result=self.mail_transport.send(outgoing)
        except DeliveryFailed:
            with self.store.transaction() as conn:
                message.update(status='queued',delivery_reason='smtp_rejected_or_not_submitted')
                self.store.put('messages',message,conn)
                self.store.log('email_delivery_failed','Email submission failed before acceptance; queued for retry',{'message_id':message_id},conn)
            raise RuntimeError('Email submission failed; queued for retry') from None
        except Exception:
            result={'status':'outcome_unknown'}
        with self.store.transaction() as conn:
            status=result.get('status') if isinstance(result,dict) else None
            if status=='smtp_accepted':
                message.update(status='sent',sent_at=self.store.clock(),delivery_reason='smtp_accepted')
                self.store.log('email_sent','Outgoing email accepted by mail server; inbox delivery not confirmed',{'message_id':message_id,'conversation_id':message['conversation_id']},conn,key='email-sent:'+message_id)
            elif status=='simulated' and self.mail_status['mode']=='simulated':
                message.update(status='delivered',delivered_at=self.store.clock(),transport='simulated',delivery_reason='offline_simulation')
                self.store.log('email_sent','Offline email delivery simulated; no real email sent',{'message_id':message_id,'simulated':True},conn,key='email-sent:'+message_id)
            else:
                message.update(status='delivery_unknown',delivery_reason='smtp_acceptance_unknown')
                self.store.log('email_delivery_unknown','Email acceptance is unknown; automatic retry blocked',{'message_id':message_id},conn,key='email-unknown:'+message_id)
            self.store.put('messages',message,conn)

    def reply(self, conversation_id: str, text: str, *, sender: str | None = None,
              email_message_id: str | None = None, source_id: str | None = None,
              transport: str = 'simulated', in_reply_to: list | None = None,
              references: list | None = None, subject: str = '', booking_eligible: bool = True, conn=None) -> dict:
        """Persist an uninterpreted email and queue one bounded agent episode.

        ``conversation_id`` identifies an existing conversation (1..128 chars).
        ``text`` is the decoded, nonempty plain-text body, at most 100000 chars;
        quoted history and signatures remain intact for the model to interpret.
        ``sender`` is a validated email address and must match the watch recipient.
        Optional RFC message ID, source ID and header arrays retain provenance.
        ``subject`` is decoded header text (0..512 characters, one line).
        ``booking_eligible`` records trustworthy direct thread correlation, not
        consent. Only the agent interprets consent and client-detail changes.
        The default simulated transport is internal software-test ingestion;
        real mail enters via receive_emails, which verifies sender and threading.
        """
        conversation_id = clean_text(conversation_id, 'conversation_id', 128)
        text = clean_text(text, 'text', 100000)
        if not text:
            raise ValueError('text must not be empty')
        if type(booking_eligible) is not bool:
            raise ValueError('booking_eligible must be a boolean')
        if transport not in {'real','simulated'}:
            raise ValueError('transport must be real or simulated')
        def header(value,name,maximum):
            if value is None: return None
            value=clean_text(value,name,maximum)
            if not value or any(ord(c)<32 or ord(c)==127 for c in value):
                raise ValueError(name+' must be nonempty single-line text')
            return value
        subject=clean_text(subject,'subject',512)
        if any(ord(c)<32 or ord(c)==127 for c in subject):
            raise ValueError('subject must be single-line text')
        email_message_id=header(email_message_id,'email_message_id',512)
        source_id=header(source_id,'source_id',200)
        def header_list(values,name):
            if values is None: return []
            if not isinstance(values,list) or len(values)>200:
                raise ValueError(name+' must be an array of at most 200 message IDs')
            return [header(value,name,512) for value in values]
        in_reply_to=header_list(in_reply_to,'in_reply_to')
        references=header_list(references,'references')
        with self.store._using(conn) as conn:
            conversation = self.store.get('conversations', conversation_id, conn)
            if not conversation:
                raise ValueError('Unknown conversation')
            watch = self.store.get('watches', conversation['watch_id'], conn)
            if watch['state']=='deleted': raise ValueError('Watch is deleted')
            read_only = watch['state'] in {'confirmed', 'outcome_unknown', 'booking'}
            if not any(m['conversation_id'] == conversation_id and m['direction'] == 'outbound'
                       and m['status'] in {'delivered','sent'} for m in self.store.list('messages', conn)):
                raise ValueError('A queued notification must be delivered before receiving a reply')
            client = self.store.get('clients', conversation['client_id'], conn)
            expected_sender=client['details'].get('email','')
            sender=validate_client({'email':expected_sender if sender is None else sender})['email']
            if sender.casefold()!=expected_sender.casefold():
                raise ValueError('Sender does not match the conversation recipient')
            message = {'id': new_id(), 'conversation_id': conversation_id, 'direction': 'inbound',
                       'body': text, 'status': 'received', 'created_at': self.store.clock(),
                       'read_only': read_only, 'sender':sender,'to':self._mailbox(conn),'subject':subject,'transport':transport,
                       'email_message_id':email_message_id,'source_id':source_id,
                       'in_reply_to':in_reply_to or [],'references':references or [],
                       'booking_eligible':booking_eligible and not read_only}
            self.store.put('messages', message, conn)
            conversation['inbound_revision'] = conversation.get('inbound_revision', 0) + 1
            conversation['latest_inbound_id'] = message['id']
            if not read_only:
                conversation['state'] = 'queued'
            self.store.put('conversations', conversation, conn)
            return self.store.event('agent_episode', {'conversation_id': conversation_id, 'message_id': message['id'],
                                     'read_only':read_only}, 'reply:'+message['id'], conn)

    def receive_emails(self) -> int:
        """Persist fresh, correlated replies once and queue bounded agent events.

        UID receipts, raw inbound message, agent event and
        cursor advance commit together. Unrelated mail stores UID metadata only.
        Sender must match this watch's recipient; subjects alone never correlate.
        """
        if not self.mail_transport or not self.mail_status['configured']: return 0
        account=self.mail_transport.account_id
        cursor=self.store.get('mail_cursors',account)
        known=[m.get('email_message_id') for m in self.store.list('messages')
               if m.get('direction')=='outbound' and m.get('transport')=='real'
               and m.get('status') in {'sent','sending','delivery_unknown'} and m.get('email_message_id')]
        records=self.mail_transport.receive(cursor=cursor,known_message_ids=known)
        count=0
        for incoming in records:
            source=incoming.get('source_id')
            if not isinstance(source,str) or not source or len(source)>200: continue
            uid=incoming.get('uid'); validity=incoming.get('uid_validity')
            if type(uid) is not int or uid<0 or not isinstance(validity,str): continue
            receipt_id=hashlib.sha256((account+':'+source).encode()).hexdigest()
            with self.store.transaction() as conn:
                previous=self.store.get('mail_cursors',account,conn)
                if not previous or previous['uid_validity']!=validity or uid>previous['last_uid']:
                    self.store.put('mail_cursors',{'id':account,'uid_validity':validity,'last_uid':uid},conn)
                if incoming.get('initialization'): continue
                if self.store.get('mail_receipts',receipt_id,conn): continue
                receipt={'id':receipt_id,'account_id':account,'source_id':source,'state':'ignored','created_at':self.store.clock()}
                if incoming.get('ignored'):
                    self.store.put('mail_receipts',receipt,conn); continue
                message_id=incoming.get('message_id','')
                if any(r.get('email_message_id')==message_id and r.get('state') in {'accepted','invalid_content'} and r.get('account_id')==account
                       for r in self.store.list('mail_receipts',conn)):
                    self.store.put('mail_receipts',receipt,conn); continue
                references=incoming.get('references',[])
                parents=incoming.get('in_reply_to',[])
                if isinstance(parents,str): parents=[parents]
                if not isinstance(references,list) or not isinstance(parents,list):
                    self.store.put('mail_receipts',receipt,conn); continue
                parents=list(dict.fromkeys(parent for parent in parents if isinstance(parent,str)))
                eligible=[m for m in self.store.list('messages',conn) if m.get('direction')=='outbound' and m.get('conversation_id')
                          and m.get('transport')=='real' and m.get('status') in {'sent','sending','delivery_unknown'}]
                candidates=[m for m in eligible if m.get('email_message_id') in references+parents]
                conflicting_references=len({m['conversation_id'] for m in candidates})>1
                direct=[m for m in eligible if m.get('email_message_id') in parents]
                clear_parent=len(parents)==1 and len(direct)==1
                if len(parents)>1:
                    self.store.put('mail_receipts',receipt,conn); continue
                if clear_parent:
                    outbound=direct[0]
                else:
                    fallback=[m for m in eligible if m.get('email_message_id') in references]
                    if len({m['conversation_id'] for m in fallback})!=1:
                        self.store.put('mail_receipts',receipt,conn); continue
                    outbound=fallback[-1]
                if not message_id:
                    self.store.put('mail_receipts',receipt,conn); continue
                conversation=self.store.get('conversations',outbound['conversation_id'],conn)
                if self.store.get('watches',conversation['watch_id'],conn)['state']=='deleted':
                    self.store.put('mail_receipts',receipt,conn); continue
                client=self.store.get('clients',conversation['client_id'],conn)
                if incoming.get('sender','').casefold()!=client['details'].get('email','').casefold():
                    self.store.put('mail_receipts',receipt,conn); continue
                if outbound['status'] in {'sending','delivery_unknown'}:
                    # A correlated reply from the expected recipient proves this
                    # notification reached them even if its SMTP response was lost.
                    outbound.update(status='sent',delivery_reason='recipient_reply_received',sent_at=self.store.clock())
                    self.store.put('messages',outbound,conn)
                    self.store.log('email_sent','Email delivery confirmed by recipient reply',
                        {'message_id':outbound['id'],'conversation_id':conversation['id']},conn,key='email-sent:'+outbound['id'])
                try:
                    event=self.reply(conversation['id'],incoming['body'],sender=incoming['sender'],
                        email_message_id=message_id,source_id=source,transport='real',
                        in_reply_to=parents,references=references,subject=incoming.get('subject',''),
                        booking_eligible=clear_parent and not conflicting_references,conn=conn)
                except (ValueError,TypeError,KeyError):
                    # Invalid transport content must still supersede an older
                    # in-flight decision. This marker describes validation only;
                    # no semantic meaning is extracted from the rejected body.
                    event=self.reply(conversation['id'],'[Email body unavailable: content failed input validation.]',
                        sender=incoming['sender'],email_message_id=message_id,source_id=source,transport='real',
                        in_reply_to=parents,references=references,booking_eligible=False,conn=conn)
                    receipt['state']='invalid_content'
                else:
                    receipt['state']='accepted'
                receipt.update(email_message_id=message_id,event_id=event['id'])
                self.store.put('mail_receipts',receipt,conn)
                self.store.log('email_received','Incoming email fetched from mailbox; waiting for agent processing',
                    {'conversation_id':conversation['id'],'event_id':event['id'],'message_id':event['payload']['message_id']},conn,key='received:'+receipt_id)
                count+=1
        return count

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
        runtime=self.store.get('app_meta','daemon_runtime') or {}
        mail=dict(self.mail_status,configured_mode=self.mail_status['mode'],daemon_mode=runtime.get('mail_mode'),
            daemon_last_seen=runtime.get('last_seen'),daemon_reason=runtime.get('mail_reason'),daemon_model_kind=runtime.get('model_kind'),
            daemon_fresh=runtime.get('last_seen') is not None and 0<=self.store.clock()-runtime['last_seen']<=600)
        logs=self.store.logs()
        messages={message['id']:message for message in result['messages']}
        events={event['id']:event for event in self.store.events()}
        for entry in logs:
            if entry['kind'] not in EMAIL_LOG_KINDS: continue
            details=entry.get('details',{})
            linked_event=events.get(details.get('event_id'),{})
            if entry['kind']=='email_received':
                entry['message']='Incoming email fetched from mailbox'
                if linked_event.get('kind')=='agent_episode':
                    entry['message']+='; waiting for agent processing'
            elif entry['kind']=='email_queued':
                entry['message']='Outgoing email queued; waiting to be sent'
            message_id=details.get('message_id')
            if not message_id and entry['kind']=='email_received':
                message_id=linked_event.get('payload',{}).get('message_id')
            message=messages.get(message_id)
            if not message: continue
            kind=entry['kind']
            # The event's stage is historical, not the message's later status.
            if kind=='email_sent':
                if 'sent_body' not in message or 'sent_subject' not in message: continue
                body,subject=message['sent_body'],message['sent_subject']
                status='Delivery simulated' if details.get('simulated') else 'Accepted by mail server; inbox delivery not confirmed'
                if message.get('delivery_reason')=='recipient_reply_received': status='Receipt confirmed by user reply'
            else:
                body,subject=message.get('body',''),message.get('subject','')
                state=str(details.get('state') or 'stopped')
                status={'email_queued':'Queued to send','email_received':'Fetched from mailbox',
                    'email_processing_started':'Agent processing',
                    'email_processing_completed':'Processed: '+PROCESSING_OUTCOMES.get(state,state.replace('_',' ')),
                    'email_delivery_failed':'Send failed; queued for retry',
                    'email_delivery_unknown':'Delivery uncertain'}.get(kind,'Unknown')
            entry['email']={'from':message.get('sender',''),
                'to':message.get('to',''), 'subject':subject, 'body':body,
                'direction':message.get('direction',''), 'status':status}
        result.update(jobs=self.store.jobs(), events=self.store.events(), daemon_logs=logs, mail=mail,
                      inventory=self.provider.inventory() if callable(getattr(self.provider,'inventory',None)) else [],
                      provider_bookings=self.provider.bookings() if callable(getattr(self.provider,'bookings',None)) else [])
        return result

    def reset(self) -> None:
        """Clear all simulated app/provider state. Stop the worker before resetting."""
        self.store.reset()
