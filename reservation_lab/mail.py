"""TLS email transport and explicit reply consent, implemented with stdlib only.

Real transport uses a configured application mailbox. It never uses watch
recipients as sender credentials. ``SimulatedMailTransport`` is opt-in software
plumbing for tests/evals and does not send or receive real email.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses
import hashlib
import imaplib
import json
import math
import os
from pathlib import Path
import re
import smtplib
import ssl

from .domain import clean_text, validate_client

MAX_EMAIL_BYTES = 262144
MAIL_BATCH = 25
UID_WINDOW = 1000
MAX_HEADER_BYTES = 8192


class DeliveryFailed(RuntimeError):
    """Known unsuccessful submission; retrying cannot duplicate an accepted email."""


class DeliveryUnknown(RuntimeError):
    """SMTP acceptance cannot be established; automatic retry is unsafe."""


class MailUnavailable(RuntimeError):
    """No mail transport is configured. Queued email must remain pending."""


def load_dotenv(path='.env'):
    """Load simple KEY=value assignments without evaluating or expanding values.

    Existing environment variables win. Matching single/double quotes are
    removed. Comments/blank lines are ignored. Files are limited to 64 KiB.
    Passwords belong in this ignored file or the process environment, not code.
    """
    source = Path(path)
    if not source.exists(): return
    if source.stat().st_size > 65536: raise ValueError('.env exceeds 65536 bytes')
    for number, line in enumerate(source.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'): continue
        if line.startswith('export '): line = line[7:].lstrip()
        key, separator, value = line.partition('=')
        key, value = key.strip(), value.strip()
        if not separator or not re.fullmatch(r'[A-Z_][A-Z0-9_]*', key):
            raise ValueError(f'Invalid .env assignment on line {number}')
        if value[:1] in {'"', "'"}:
            if len(value)<2 or value[-1] != value[0]:
                raise ValueError(f'Unclosed .env quote on line {number}')
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _header(value, name, maximum=254):
    value = clean_text(value, name, maximum)
    if any(ord(c)<32 or ord(c)==127 for c in value): raise ValueError(f'{name} must be one line')
    return value


@dataclass(frozen=True)
class MailSettings:
    """Application mailbox settings; secrets are omitted from repr/status.

    SMTP uses implicit TLS on port 465; IMAP uses TLS on port 993. ``MAIL_USER``
    and ``MAIL_PASSWORD`` are convenience defaults for both credential pairs.
    Gmail hosts are the defaults when a mailbox user is set. MAIL_FROM defaults
    to SMTP_USER; recipients always come from the individual watch.
    """
    smtp_host: str = ''
    smtp_port: int = 465
    smtp_user: str = ''
    smtp_password: str = field(default='', repr=False)
    mail_from: str = ''
    imap_host: str = ''
    imap_port: int = 993
    imap_user: str = ''
    imap_password: str = field(default='', repr=False)
    imap_mailbox: str = 'INBOX'
    poll_interval: float = 30

    @classmethod
    def from_env(cls, env=None):
        """Read SMTP_*, IMAP_* and MAIL_* names; reject invalid ports/headers."""
        env = os.environ if env is None else env
        user = env.get('MAIL_USER', '')
        password = env.get('MAIL_PASSWORD', '')
        smtp_user, imap_user = env.get('SMTP_USER', user), env.get('IMAP_USER', user)
        def port(name, default):
            try: value=int(env.get(name, default))
            except (ValueError, TypeError): raise ValueError(f'{name} must be an integer port') from None
            if not 1<=value<=65535: raise ValueError(f'{name} must be 1..65535')
            return value
        try: interval=float(env.get('MAIL_POLL_INTERVAL',30))
        except (ValueError, TypeError): raise ValueError('MAIL_POLL_INTERVAL must be seconds from 1 through 3600') from None
        if not math.isfinite(interval) or not 1<=interval<=3600:
            raise ValueError('MAIL_POLL_INTERVAL must be seconds from 1 through 3600')
        result=cls(smtp_host=_header(env.get('SMTP_HOST','smtp.gmail.com' if smtp_user else ''),'SMTP_HOST'),
            smtp_port=port('SMTP_PORT',465), smtp_user=_header(smtp_user,'SMTP_USER'),
            smtp_password=env.get('SMTP_PASSWORD',password), mail_from=_header(env.get('MAIL_FROM',smtp_user),'MAIL_FROM'),
            imap_host=_header(env.get('IMAP_HOST','imap.gmail.com' if imap_user else ''),'IMAP_HOST'),
            imap_port=port('IMAP_PORT',993), imap_user=_header(imap_user,'IMAP_USER'),
            imap_password=env.get('IMAP_PASSWORD',password),
            imap_mailbox=_header(env.get('IMAP_MAILBOX','INBOX'),'IMAP_MAILBOX'),poll_interval=interval)
        if result.mail_from: validate_client({'email':result.mail_from})
        return result

    @property
    def configured(self):
        return bool(self.smtp_host and self.smtp_user and self.smtp_password and self.mail_from
                    and self.imap_host and self.imap_user and self.imap_password and self.imap_mailbox)

    @property
    def status(self):
        return {'mode':'real' if self.configured else 'unconfigured','configured':self.configured,
                'reason':'SMTP and IMAP configured; email is real, reservations are simulated.' if self.configured else
                'Email credentials are missing. Configure the application mailbox in .env; queued messages have not been sent.'}


def fresh_reply(body: str) -> str:
    """Keep only newly written plain text, before quoted/forwarded history/signature.

    Commands in quoted history must never authorize a booking. HTML-only mail
    is not accepted by the transport; Gmail's ordinary replies include plain text.
    """
    lines=[]
    for line in body.splitlines():
        stripped=line.strip()
        if (stripped.startswith('>') or stripped=='--' or stripped=='-- ' or
            re.fullmatch(r'(?i)on .+wrote\s*:',stripped) or
            re.match(r'(?i)^[- ]*(original message|forwarded message)[- :]*$',stripped) or
            stripped=='-- Reservation Lab reply instructions --'):
            break
        lines.append(line)
    text=clean_text('\n'.join(lines),'email reply',5000)
    if not text: raise ValueError('Reply has no new plain text')
    return text


def parse_reply(body: str, offer_id: str) -> dict:
    """Accept exact fresh confirmation for the header-correlated reservation.

    The whole fresh reply must be ``Yes, book this reservation`` (case
    insensitive, optional final period/exclamation). Questions, extra prose,
    negation and quoted history do not grant consent. Legacy AUTHORIZE and
    DETAILS commands remain accepted for existing clients without being added
    to customer emails. The service also checks the referenced client version.
    """
    text=fresh_reply(body)
    friendly=bool(re.fullmatch(r'yes, book this reservation[.!]?',text,re.IGNORECASE|re.ASCII))
    authorized=False; updates={}; details_seen=False
    prose=[]
    for line in text.splitlines():
        line=line.strip()
        if line.startswith('AUTHORIZE '):
            if line != 'AUTHORIZE '+offer_id: raise ValueError('Authorization does not match the selected offer')
            authorized=True
        elif line.startswith('DETAILS '):
            if details_seen: raise ValueError('Use one DETAILS object per reply')
            details_seen=True
            try: candidate=json.loads(line[8:])
            except (ValueError, TypeError): raise ValueError('DETAILS requires a valid JSON object') from None
            updates=validate_client(candidate,partial=True)
        else:
            prose.append(line)
    if authorized and re.search(r"\b(no|not|don't|stop|wait|cancel)\b",' '.join(prose),re.IGNORECASE):
        authorized=False
    source='friendly' if friendly else 'legacy' if authorized else None
    return {'text':text,'authorize':friendly or authorized,'client_updates':updates,'authorization_source':source}


class SimulatedMailTransport:
    """Explicit offline transport for tests/evals. Never evidence of real delivery."""
    status={'mode':'simulated','configured':True,'reason':'Explicit offline email simulation; no messages leave this computer.'}
    account_id='simulated'; poll_interval=30
    def send(self,message): return {'status':'simulated'}
    def receive(self,**kwargs): return []


class SMTPIMAPTransport:
    """Bounded TLS SMTP/IMAP access to one application mailbox.

    Passwords are never included in status/errors. ``receive`` examines at most
    25 UID headers per poll and fetches bodies only for app message references,
    each at most 256 KiB. Cursor metadata is persisted by Service after handling
    each message. BODY.PEEK avoids changing read flags or deleting mailbox mail.
    """
    def __init__(self,settings):
        self.settings=settings; self.status=settings.status; self.poll_interval=settings.poll_interval
        identity='\0'.join((settings.imap_host,settings.imap_user,settings.imap_mailbox))
        self.account_id=hashlib.sha256(identity.encode()).hexdigest()[:32]

    def check_connection(self):
        """Verify SMTP/IMAP authentication without submitting or reading email."""
        if not self.settings.configured: raise MailUnavailable('Email is unconfigured')
        smtp=None; imap=None
        try:
            smtp=smtplib.SMTP_SSL(self.settings.smtp_host,self.settings.smtp_port,timeout=15,context=ssl.create_default_context())
            smtp.login(self.settings.smtp_user,self.settings.smtp_password)
            imap=imaplib.IMAP4_SSL(self.settings.imap_host,self.settings.imap_port,ssl_context=ssl.create_default_context(),timeout=15)
            imap.login(self.settings.imap_user,self.settings.imap_password)
        except Exception:
            raise RuntimeError('SMTP or IMAP authentication failed. Check the local mailbox settings and app password.') from None
        finally:
            if smtp is not None:
                try: smtp.close()
                except Exception: pass
            if imap is not None:
                try: imap.logout()
                except Exception: pass

    def send(self,message):
        """Submit once; return SMTP acceptance, known failure or uncertainty.

        ``message`` supplies to/body/email_message_id/subject, optional references
        and in_reply_to. Stable IDs support threading but SMTP is not idempotent.
        Service durably marks sending before invoking this method.
        """
        if not self.settings.configured: raise MailUnavailable('Email is unconfigured')
        settings=self.settings
        target=validate_client({'email':message['to']})['email']
        email=EmailMessage()
        email['From']=settings.mail_from; email['To']=target
        email['Reply-To']=settings.mail_from
        email['Subject']=_header(message.get('subject','Reservation watch — simulated reservation'),'subject',200)
        email['Message-ID']=_header(message['email_message_id'],'Message-ID',512)
        email['X-Reservation-Lab']='outbound'
        if message.get('in_reply_to'): email['In-Reply-To']=_header(message['in_reply_to'],'In-Reply-To',512)
        if message.get('references'): email['References']=' '.join(_header(r,'References',512) for r in message['references'][-20:])
        email.set_content(message['body'])
        smtp=None; submitting=False
        try:
            smtp=smtplib.SMTP_SSL(settings.smtp_host,settings.smtp_port,timeout=15,context=ssl.create_default_context())
            smtp.login(settings.smtp_user,settings.smtp_password)
            submitting=True
            refused=smtp.send_message(email,from_addr=settings.mail_from,to_addrs=[target])
            if refused: raise DeliveryFailed('Recipient rejected')
            return {'status':'smtp_accepted'}
        except (smtplib.SMTPRecipientsRefused,smtplib.SMTPSenderRefused,smtplib.SMTPDataError) as exc:
            raise DeliveryFailed('SMTP rejected message') from None
        except DeliveryFailed: raise
        except Exception:
            if submitting: raise DeliveryUnknown('SMTP acceptance is unknown') from None
            raise DeliveryFailed('SMTP connection or authentication failed') from None
        finally:
            if smtp is not None:
                try: smtp.close()
                except Exception: pass

    @staticmethod
    def _bytes(data):
        return b''.join(item[1] for item in data if isinstance(item,tuple) and isinstance(item[1],bytes))

    @staticmethod
    def _refs(message, field='References'):
        values=' '.join(str(value) for value in message.get_all(field,[]))
        return list(dict.fromkeys(re.findall(r'<[^<>\s]{1,500}>',values)))[-100:]

    def receive(self,cursor=None,known_message_ids=None):
        """Return incoming app replies and opaque ignored-UID metadata.

        First connection starts at the current mailbox end (old inbox messages
        are not imported). Later polls resume durable UIDVALIDITY/UID state.
        A validity change rescans bounded headers, with Message-ID deduplication
        in Service preventing replay. Unrelated bodies are never downloaded.
        """
        if not self.settings.configured: return []
        mailbox=None
        try:
            mailbox=imaplib.IMAP4_SSL(self.settings.imap_host,self.settings.imap_port,ssl_context=ssl.create_default_context(),timeout=15)
            mailbox.login(self.settings.imap_user,self.settings.imap_password)
            status,_=mailbox.select(self.settings.imap_mailbox,readonly=True)
            if status!='OK': raise RuntimeError('Mailbox unavailable')
            def number(name,default):
                _,values=mailbox.response(name)
                return int(values[0]) if values and values[0] else default
            validity=str(number('UIDVALIDITY',0)); last=number('UIDNEXT',1)-1
            if cursor is None and not known_message_ids:
                return [{'source_id':f'{validity}:{last}','uid_validity':validity,'uid':last,'ignored':True,'initialization':True}]
            start=int(cursor.get('last_uid',0))+1 if cursor and cursor.get('uid_validity')==validity else 1
            if start>last: return []
            window_end=min(last,start+UID_WINDOW-1)
            status,data=mailbox.uid('search',None,'UID',f'{start}:{window_end}')
            if status!='OK': raise RuntimeError('Mailbox search failed')
            uids=[uid for uid in (data[0] or b'').split() if uid.isdigit() and start<=int(uid)<=window_end][:MAIL_BATCH]
            if not uids:
                return [{'source_id':f'{validity}:{window_end}','uid_validity':validity,'uid':window_end,'ignored':True,'cursor_advance':True}]
            records=[]; known=set(known_message_ids or [])
            for uid in uids:
                record={'source_id':f'{validity}:{uid.decode()}','uid_validity':validity,'uid':int(uid),'ignored':True}
                status,data=mailbox.uid('fetch',uid,'(BODY.PEEK[HEADER.FIELDS (FROM TO MESSAGE-ID IN-REPLY-TO REFERENCES AUTO-SUBMITTED X-RESERVATION-LAB)]<0.8192> RFC822.SIZE)')
                if status!='OK': break  # Never advance beyond an unsuccessful fetch.
                raw=self._bytes(data)
                if len(raw)>MAX_HEADER_BYTES: records.append(record); continue
                headers=BytesParser(policy=policy.default).parsebytes(raw)
                refs=self._refs(headers)
                parents=self._refs(headers,'In-Reply-To')
                metadata=b' '.join(d[0] if isinstance(d,tuple) else d for d in data if isinstance(d,(tuple,bytes)))
                size_match=re.search(rb'RFC822.SIZE\s+(\d+)',metadata)
                if not size_match: break
                if int(size_match[1])>MAX_EMAIL_BYTES or not known.intersection(refs+parents): records.append(record); continue
                if headers.get('X-Reservation-Lab')=='outbound' or str(headers.get('Auto-Submitted','no')).lower()!='no':
                    records.append(record); continue
                message_id=str(headers.get('Message-ID',''))
                if message_id in known: records.append(record); continue
                status,data=mailbox.uid('fetch',uid,'(BODY.PEEK[]<0.262145>)')
                if status!='OK': break
                raw=self._bytes(data)
                if len(raw)>MAX_EMAIL_BYTES: records.append(record); continue
                incoming=BytesParser(policy=policy.default).parsebytes(raw)
                part=incoming.get_body(preferencelist=('plain',))
                senders=getaddresses(incoming.get_all('From',[]))
                if part is None or len(senders)!=1: records.append(record); continue
                try:
                    body=part.get_content()
                    fresh_reply(body)
                    sender=validate_client({'email':senders[0][1]})['email']
                    message_id=_header(message_id,'Message-ID',512)
                    if not re.fullmatch(r'<[^<>\s]+>',message_id): raise ValueError('Missing Message-ID')
                except (ValueError,UnicodeError,LookupError): records.append(record); continue
                record.update(ignored=False,message_id=message_id,references=self._refs(incoming),
                    in_reply_to=self._refs(incoming,'In-Reply-To'),sender=sender,body=body)
                records.append(record)
            return records
        except Exception:
            raise RuntimeError('IMAP connection, authentication or mailbox polling failed') from None
        finally:
            if mailbox is not None:
                try: mailbox.logout()
                except Exception: pass
