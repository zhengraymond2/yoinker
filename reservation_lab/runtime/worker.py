"""One restartable worker: polling, configured email delivery and bounded episodes."""
from __future__ import annotations

import time

from ..agent import Agent
from ..clients.mail import MailUnavailable


class Worker:
    """Process durable jobs from ``service.store`` with an optional real model.

    ``model=None`` deliberately does not substitute scripted behavior. Replies
    instead reach a visible, recoverable model_unconfigured state.
    """

    def __init__(self, service, model=None, tool_budget=8):
        if isinstance(tool_budget, bool) or not isinstance(tool_budget, int) or not 1 <= tool_budget <= 100:
            raise ValueError('tool_budget must be an integer from 1 through 100')
        self.service = service
        self.model = model
        self.tool_budget = tool_budget
        self.model_kind = getattr(model, 'configuration', {}).get(
            'kind', 'unconfigured' if model is None else 'custom_model')
        self._next_mail_poll = 0
        self._heartbeat()
        service.store.log('worker_started', 'Reservation daemon started', {
            'mail_mode': service.mail_status['mode'], 'model_kind': self.model_kind})
        if not service.mail_status['configured']:
            service.store.log('mail_unconfigured','Email credentials missing; messages remain queued',key='mail-unconfigured')

    def _heartbeat(self):
        mail = self.service.mail_status
        settings = getattr(self.service.mail_transport, 'settings', None)
        self.service.store.put('app_meta', {
            'id': 'daemon_runtime',
            'mail_mode': mail['mode'],
            'mail_reason': mail['reason'],
            'mail_from': getattr(settings, 'mail_from', ''),
            'model_kind': self.model_kind,
            'last_seen': self.service.store.clock(),
        })

    def tick(self) -> bool:
        """Poll active watches then process one leased job; return whether work ran.

        A single worker process is supported. Leases last 600 seconds, longer
        than the bounded model request timeout. Crashed jobs replay safely.
        """
        store = self.service.store
        self._heartbeat()
        try:
            self.service.poll()
        except Exception as exc:
            store.log('worker_error','Reservation polling failed; daemon will retry',{'reason_code':type(exc).__name__},key='poll-error:'+str(int(store.clock()//60)))
        if self.service.mail_status['configured'] and store.clock()>=self._next_mail_poll:
            self._next_mail_poll=store.clock()+self.service.mail_transport.poll_interval
            try:
                self.service.receive_emails()
            except Exception as exc:
                store.log('worker_error','Email polling failed; daemon will retry',{'reason_code':type(exc).__name__},key='mail-poll-error:'+str(int(store.clock()//60)))
        job = store.claim(lease_seconds=600)
        if job is None:
            return False
        try:
            if job['kind'] == 'deliver_message':
                self.service.deliver(job['payload']['message_id'])
            elif job['kind'] == 'agent_episode':
                payload = job['payload']
                Agent(store, self.service.provider, self.model, self.tool_budget).run(
                    payload['conversation_id'], self._event_id(job['id']))
            else:
                raise ValueError('Unknown job kind: '+job['kind'])
            store.finish(job['id'])
        except MailUnavailable:
            store.retry(job['id'],'Email is unconfigured',delay=30)
        except Exception as exc:
            store.log('worker_error','Job failed; work retained for retry',{'job_id':job['id'],'reason_code':type(exc).__name__})
            store.retry(job['id'],type(exc).__name__,delay=min(60,2 ** min(job['attempts'],5)))
        self._heartbeat()
        return True

    def _event_id(self, job_id):
        for event in self.service.store.events():
            if event['job_id'] == job_id:
                return event['id']
        raise ValueError('Agent job has no durable event')

    def run(self, poll_interval=2) -> None:
        """Run until interrupted; ``poll_interval`` is a positive number of seconds."""
        if isinstance(poll_interval, bool) or not isinstance(poll_interval, (int, float)) or not 0 < poll_interval <= 60:
            raise ValueError('poll_interval must be greater than 0 and at most 60')
        while True:
            self.tick()
            time.sleep(poll_interval)
