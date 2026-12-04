"""Escaped HTML pages for the local reservation UI."""
from datetime import date, datetime, timedelta, timezone
from html import escape
from importlib.resources import files
import json
from urllib.parse import urlencode

from ..service import EMAIL_LOG_KINDS


UNCONFIGURED_MAIL = {'mode':'unconfigured','configured':False,
                     'reason':'SMTP and IMAP credentials have not been configured.'}


def _e(value):
    return escape(str(value), quote=True)


def _details(value, title='Inspect data', kind=None):
    attribute = ' data-detail-kind="' + _e(kind) + '"' if kind else ''
    return '<details' + attribute + '><summary>' + _e(title) + '</summary><pre>' + _e(json.dumps(value, indent=2)) + '</pre></details>'


def _input(name, label, value='', kind='text', extra=''):
    return f'<label>{_e(label)}<input type="{_e(kind)}" name="{_e(name)}" value="{_e(value)}" {extra}></label>'


def _form(csrf, action, contents):
    return f'<form method="post" action="{action}">{csrf}{contents}</form>'


def _mail_notice(mail, operator=False):
    # Web and worker processes may have different flags/environments. Only a
    # fresh worker heartbeat describes the transport the daemon is actually using.
    configured_mode = mail.get('configured_mode',mail.get('mode','unconfigured'))
    daemon_mode = mail.get('daemon_mode')
    last_seen = mail.get('daemon_last_seen')
    fresh = mail.get('daemon_fresh') is True
    style = 'warning'
    if fresh and daemon_mode == 'simulated':
        text = 'Daemon is running in simulated email mode. No real email is sent.'
    elif fresh and daemon_mode == 'real':
        text = 'Daemon is running with real email transport. SMTP acceptance is recorded for each sent message.'
        style = 'connected'
    elif fresh and daemon_mode == 'unconfigured':
        text = 'Daemon is running; email is not configured. Notifications remain queued.'
    elif last_seen is not None or daemon_mode is not None:
        text = 'Daemon status is stale; current email delivery status is unknown. Check that the worker is running.'
    else:
        text = 'Daemon has not been observed. Start the worker to send notifications and process email replies.'
    extra = ''
    if operator:
        configured_label = {'real':'real SMTP/IMAP','simulated':'simulated email (offline)',
                            'unconfigured':'unconfigured'}.get(configured_mode,'unconfigured')
        extra = '<p class="muted">Web configuration: ' + _e(configured_label) + '. Configuration does not prove delivery.</p>'
        if last_seen is not None:
            extra += '<p class="muted">Last daemon heartbeat: ' + _e(_timestamp(last_seen)) + '.</p>'
        if (fresh and daemon_mode == 'unconfigured') or (not fresh and configured_mode == 'unconfigured'):
            extra += '<p class="muted">Configure the mailbox locally using the README email setup, then restart the worker.</p>'
    return f'<aside class="notice {style}"><p>{_e(text)}</p>' + extra + '</aside>'


def _home(state, csrf, user=None):
    start = date.today() + timedelta(days=7)
    end = start + timedelta(days=2)
    fields = ''.join([
        _input('location','Location','Pine Lake',extra='required maxlength="120"'),
        '<div class="form-row">' + _input('start_date','Arrival',start.isoformat(),'date','required')
        + _input('end_date','Departure',end.isoformat(),'date','required') + '</div>',
        '<div class="form-row">' + _input('group_size','Guests',2,'number','min="1" max="20" required')
        + '<label>Vehicle<select name="vehicle_type"><option value="car">Car</option><option value="rv">RV</option><option value="tent">Tent</option></select></label></div>',
        _input('vehicle_length','Vehicle length (feet)',0,'number','min="0" max="60"'),
        '<p class="muted small">' + ('Your contact details and preferences come from <a href="/profile">your profile</a>.' if user
            else 'Sign in with Google above to create a watch.') + '</p>',
        '<button' + ('' if user else ' disabled') + '>Create watch</button>'
    ])
    clients = {c['id']:c.get('details',{}) for c in state['clients']}
    cards = []
    for watch in reversed(state['watches']):
        if watch.get('state') == 'deleted' or not user or watch.get('user_id') != user['id']:
            continue
        client = clients.get(watch.get('client_id'),{})
        status = watch.get('state','active').replace('_',' ')
        size = client.get('group_size',watch.get('group_size',''))
        vehicle = client.get('vehicle_type',watch.get('vehicle_type','')).upper()
        cards.append('<article class="watch"><div class="card-heading"><h3>' + _e(watch['location'])
            + '</h3><span class="badge">' + _e(status) + '</span></div><p>'
            + _e(watch.get('start_date')) + ' → ' + _e(watch.get('end_date')) + '</p><p class="muted">'
            + _e(size) + ' guests · ' + _e(vehicle) + '</p><p class="email">Updates to '
            + _e(client.get('email','No email supplied')) + '</p></article>')
    watches = ''.join(cards) or '<div class="empty"><h3>Your next trip starts here</h3><p>Create a watch and we will email you when a matching opening appears.</p></div>'
    return _mail_notice(state.get('mail',UNCONFIGURED_MAIL)) + '<div class="home-grid"><section class="panel"><h2>Create a reservation watch</h2><p class="muted">Tell us what you are looking for. We will watch for an opening and email you.</p>' + _form(csrf,'/watches',fields) + '</section><section class="watch-list"><div class="section-heading"><h2>Your watches</h2><span class="count">' + str(len(cards)) + '</span></div>' + watches + '<p class="muted small">Reservation inventory and bookings are simulated in this learning project.</p></section></div>'


def _timestamp(value):
    try:
        return datetime.fromtimestamp(value,timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
    except (ValueError,TypeError,OverflowError,OSError):
        return 'Unknown time'


def _diagnostic_summary(records):
    # An allowlist prevents nested client details, serialized model history,
    # message bodies and transport credentials from leaking into the log HTML.
    fields = {'id','watch_id','offer_id','conversation_id','episode_id','event_id',
              'kind','name','status','state','reason_code','tool_calls','budget',
              'attempts','sequence','created_at','started_at','ended_at','updated_at',
              'available_at','lease_until','seconds','model_seconds','booking_id'}
    result_fields = {'status','reason_code','offer_id','booking_id','available',
                     'compatible','missing_fields','required_fields','retryable'}
    summaries = []
    for record in records:
        summary = {key:value for key,value in record.items() if key in fields}
        if isinstance(record.get('result'),dict):
            summary['result'] = {key:value for key,value in record['result'].items() if key in result_fields}
        summaries.append(summary)
    return summaries


def _email_contents(entry):
    email = entry.get('email')
    if entry.get('kind') not in EMAIL_LOG_KINDS or not isinstance(email,dict):
        return ''
    labels=[('Direction','Incoming' if email.get('direction')=='inbound' else 'Outgoing'),
            ('Status',email.get('status')),('From',email.get('from')),('To',email.get('to')),('Subject',email.get('subject'))]
    return '<details data-detail-kind="email"><summary>Email contents</summary>' + ''.join(
        '<p><strong>'+label+':</strong> '+_e(value or 'Not recorded')+'</p>' for label,value in labels
    ) + '<pre>'+_e(email.get('body',''))+'</pre></details>'


def _log(state, csrf):
    events = []
    for entry in reversed(state.get('daemon_logs',[])):
        kind = entry.get('kind','event')
        events.append('<li class="log-entry" data-event-id="' + _e(entry['id']) + '"><div class="log-meta"><time>' + _e(_timestamp(entry.get('created_at')))
            + '</time><span class="event-kind">' + _e(kind.replace('_',' ')) + '</span></div><p>'
            + _e(entry.get('message','')) + '</p>' + (_details(entry['details'],'Event details',kind='event') if entry.get('details') else '') + _email_contents(entry) + '</li>')
    activity = '<ol class="activity" id="log-events">' + ''.join(events) + '</ol><div class="empty" id="log-empty"' + (' hidden' if events else '') + '><p>No daemon activity yet. Create a watch, expose a matching opening in Admin, and keep the worker running.</p></div>'
    resume_forms = []
    for conversation in state['conversations']:
        watch = next((w for w in state['watches'] if w['id']==conversation['watch_id']),None)
        if watch and watch.get('state') != 'deleted' and conversation.get('state') in {'budget_exhausted','model_error','model_unconfigured','stopped'}:
            resume_forms.append(_form(csrf,'/resume','<input type="hidden" name="conversation_id" value="' + _e(conversation['id']) + '"><p>'
                + _e(conversation['state'].replace('_',' ')) + ' · conversation <code>' + _e(conversation['id']) + '</code></p><button class="quiet">Resume episode</button>'))
    diagnostics = ''.join(_details(_diagnostic_summary(state[key]),label) for label,key in [('Booking attempts','attempts'),('Agent episodes','episodes'),('Tool traces','traces'),('Durable jobs','jobs'),('Event history','events'),('Provider booking truth','provider_bookings')])
    return (
        _mail_notice(state.get('mail',UNCONFIGURED_MAIL),operator=True)
        + '<section class="panel"><div class="section-heading"><h2>Daemon activity</h2>'
        + '<a class="button quiet" href="/log">Refresh log</a></div>'
        + '<p class="muted small"><span id="log-refresh-status" role="status">Waiting for first update</span>'
        + ' · Newest first · UTC · Incoming email was fetched from the mailbox by this daemon. Processing starts when the reservation agent takes the reply. Queued outgoing email is saved locally and waiting to be sent. Sent email was accepted by SMTP; it is not a guarantee of inbox delivery.</p>' + activity + '</section>'
        + '<details class="operator-section"><summary>State, tool traces and recovery</summary>'
        + '<p class="muted small">Diagnostic summaries omit client details and model history. Email contents appear in their matching incoming, processing and outgoing activity entries.</p>'
        + '<p><a href="/api/state">Inspect raw JSON state</a> · <a href="/api/log">Inspect JSON log</a></p>'
        + ''.join(resume_forms) + diagnostics + '</details>'
    )


def _delete_button(csrf, action, key, value, label, disabled=False):
    return _form(csrf,action,'<input type="hidden" name="' + key + '" value="' + _e(value)
        + '"><button class="trash" aria-label="' + _e(label) + '" title="' + _e(label) + '"'
        + (' disabled' if disabled else '') + '><span aria-hidden="true">×</span></button>')


def _admin(state, csrf):
    start = date.today() + timedelta(days=7)
    end = start + timedelta(days=2)
    offer_form = ''.join([
        _input('location','Location','Pine Lake',extra='required'),
        '<div class="form-row">' + _input('start_date','Arrival',start.isoformat(),'date','required')
        + _input('end_date','Departure',end.isoformat(),'date','required') + '</div>',
        '<div class="form-row">' + _input('max_group_size','Maximum guests',4,'number','min="1" max="20"')
        + _input('max_vehicle_length','Maximum vehicle length (feet)',25,'number','min="0" max="60"') + '</div>',
        _input('vehicle_types','Allowed vehicles (comma separated)','tent,car,rv'),
        _input('required_fields','Vendor-required client fields','name,email,payment_reference'),
        _input('expires_after','Expires after (seconds)',3600,'number','min="1" max="31536000"'),
        '<label>Scenario<select name="scenario">' + ''.join(f'<option>{scenario}</option>' for scenario in
            ['success','unavailable','incompatible','missing_information','payment_failed','disappears','technical_error','response_lost']) + '</select></label>',
        '<button>Expose opening</button>'
    ])
    clients = {client['id']:client.get('details',{}) for client in state['clients']}
    watch_rows = []
    for watch in reversed(state['watches']):
        if watch.get('state') == 'deleted':
            continue
        client = clients.get(watch.get('client_id'),{})
        watch_rows.append('<tr><td><strong>' + _e(watch['location']) + '</strong><small class="record-id">'
            + _e(watch['id']) + '</small></td><td>' + _e(watch.get('start_date')) + '<br>'
            + _e(watch.get('end_date')) + '</td><td>' + _e(client.get('group_size',watch.get('group_size','')))
            + '</td><td>' + _e(client.get('email','No email')) + '</td><td><span class="badge">'
            + _e(watch.get('state','active').replace('_',' ').title()) + '</span></td><td>'
            + _delete_button(csrf,'/watches/delete','watch_id',watch['id'],'Delete watch for '+watch['location']) + '</td></tr>')
    watches = '<div class="table-scroll"><table><thead><tr><th>Location / watch ID</th><th>Dates</th><th>Guests</th><th>Email</th><th>Status</th><th><span class="sr-only">Actions</span></th></tr></thead><tbody>' + ''.join(watch_rows) + '</tbody></table></div>' if watch_rows else '<p class="muted">No watches. Register one on Home.</p>'
    opening_rows = []
    for offer in reversed(state['inventory']):
        active = bool(offer.get('active'))
        opening_rows.append('<tr class="opening ' + ('active' if active else 'removed') + '"><td><strong>' + _e(offer.get('location')) + '</strong><small class="record-id">'
            + _e(offer['id']) + '</small></td><td>' + _e(offer.get('start_date')) + '<br>'
            + _e(offer.get('end_date')) + '</td><td>' + _e(offer.get('max_group_size','')) + ' guests · '
            + _e(', '.join(offer.get('vehicle_types',[]))) + '</td><td><span class="badge">'
            + ('Active' if active else 'Removed') + '</span></td><td>'
            + _delete_button(csrf,'/offers/remove','offer_id',offer['id'],'Remove opening for '+str(offer.get('location','')),disabled=not active) + '</td></tr>')
    inventory = '<div class="table-scroll"><table><thead><tr><th>Location / offer ID</th><th>Dates</th><th>Limits</th><th>State</th><th><span class="sr-only">Actions</span></th></tr></thead><tbody>' + ''.join(opening_rows) + '</tbody></table></div>' if opening_rows else '<p class="muted">No openings yet.</p>'
    return '<section class="panel"><h2>Reservation watches</h2><p class="muted small">Deleting a watch stops future polling and queued reservation work. Historical records remain available in diagnostics.</p>' + watches + '</section><section class="panel"><h2>Fake provider openings</h2><p class="muted small">Inventory and bookings remain simulated. The × button removes availability.</p>' + inventory + '</section><section class="panel"><h2>Create an opening</h2><p class="muted">Fake provider control: expose an opening matching a watch to exercise polling and email.</p>' + _form(csrf,'/offers',offer_form) + '</section><details class="operator-section"><summary>Reset learning environment</summary><p>Stop the worker first. This clears watches, email records, logs, jobs and fake provider bookings.</p>' + _form(csrf,'/reset','<label class="check"><input type="checkbox" name="confirm" value="true" required>Clear this local database</label><button class="quiet">Reset scenario</button>') + '</details>'


def _profile(user, csrf, config, methods):
    if not user:
        return '<p>Sign in to view your profile.</p>'
    fields = (_input('name', 'Name', user['name'], extra='required maxlength="120" autocomplete="name"')
        + '<label>Google email<input type="email" id="google-email" value="' + _e(user['email'])
        + '" readonly autocomplete="email" aria-describedby="google-email-note"><small id="google-email-note">Managed by your Google account</small></label>'
        + _input('phone', 'Phone', user.get('phone',''), 'tel', 'maxlength="40" autocomplete="tel"')
        + '<div><label for="profile-address">Address</label><input type="text" id="profile-address" name="address" value="' + _e(user.get('address',''))
        + '" maxlength="1000" autocomplete="street-address" placeholder="Start typing your address"><p id="address-status" class="muted small" role="status" aria-live="polite"></p></div>'
        + '<label>Other preferences<textarea name="preferences" maxlength="1000">' + _e(user.get('preferences','')) + '</textarea></label>'
        + '<button>Save profile</button>')
    contacts = '<p class="muted small">Google sign-in supplies your name and email. Phone and address need your permission and may not be available in your Google account.</p><button type="button" class="quiet" id="google-contact-import" data-google-sub="' + _e(user['google_sub']) + '">Import phone and address from Google</button><p id="google-contact-status" role="status" aria-live="polite"></p>'
    saved = ''.join('<li>Apple Pay · ' + _e(method['brand'].title()) + ' ending ' + _e(method['last4']) + ' · expires '
        + _e(method['exp_month']) + '/' + _e(method['exp_year']) + '</li>' for method in methods)
    payment = '<p>No payment methods saved yet.</p>' if not saved else '<ul class="payment-methods">' + saved + '</ul>'
    if config.get('stripe_key'):
        payment += ('<form id="apple-pay-setup" data-publishable-key="' + _e(config['stripe_key']) + '">'
            + '<label class="check"><input type="checkbox" name="consent" required>I agree to save this payment method for future reservations.</label>'
            + '<input type="hidden" id="payment-pending" value="' + ('true' if user.get('stripe_setup_intent_id') and user.get('stripe_setup_intent_id') != user.get('stripe_setup_completed_id') else 'false') + '">'
            + '<p class="muted small">No charge now. Each reservation still needs your confirmation.</p><button>Set up Apple Pay</button></form>'
            + '<div id="apple-pay-element"></div>')
    else:
        payment += '<p class="muted">Apple Pay is not configured yet.</p>'
    payment += '<p id="payment-status" role="status" aria-live="polite">Apple Pay requires a supported browser, a card in Apple Wallet and a secure connection.</p>'
    return ('<div class="profile-grid"><section class="panel"><h2>Personal details</h2>' + contacts
        + _form(csrf, '/profile', fields) + '</section><section class="panel"><h2>Payment methods</h2>' + payment
        + '</section>' + _form(csrf, '/auth/logout', '<button class="quiet">Sign out</button>') + '</div>')


def render(service, csrf_token, notice='', page='home', *, user=None, account_config=None, payment_methods=()):
    """Render ``home``, ``log`` or ``admin/watches`` without embedding raw mail.

    Inputs are escaped before output. Diagnostics are allowlisted summaries;
    raw state requires explicitly opening the local ``/api/state`` endpoint.
    """
    account_config = account_config or {}
    pages = {'profile':('Your profile','YOUR ACCOUNT','Your profile.',
                         'Your details, preferences and saved payment methods.'),
             'home':('Reservation watches','PLAN YOUR NEXT TRIP','Watch for your next opening.',
                     'Set your dates. The next step arrives in your email.'),
             'log':('Daemon log','WORKER & DELIVERY STATUS','What is the daemon doing?',
                    'Watch creation, polling, email and booking activity in one place.'),
             'admin/watches':('Administration','WATCHES & FAKE INVENTORY','Manage watches and openings.',
                              'Create test availability and manage the watches the daemon is following.')}
    if page not in pages:
        raise ValueError('Unknown page')
    title, eyebrow, heading, subtitle = pages[page]
    state = service.snapshot()
    csrf = f'<input type="hidden" name="csrf" value="{_e(csrf_token)}">'
    content = (_profile(user, csrf, account_config, payment_methods) if page == 'profile' else
               _home(state, csrf, user) if page == 'home' else
               {'log':_log,'admin/watches':_admin}[page](state,csrf))
    nav = ''.join('<a class="' + ('selected' if page==name else '') + '" href="/' + name + '">' + label + '</a>'
                  for name,label in [('home','Home'),('log','Activity'),('admin/watches','Admin')]
                  if account_config.get('operator_enabled', True) or name == 'home')
    account_button = ('<a class="button quiet profile-button" href="/profile"><svg aria-hidden="true" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="12" cy="8" r="4"/><path d="M4 22v-3a8 8 0 0 1 16 0v3"/></svg>' + _e(user['name']) + '</a>') if user else (
        '<div id="g_id_onload" data-client_id="' + _e(account_config.get('client_id',''))
        + '" data-callback="onGoogleSignIn" data-nonce="' + _e(account_config.get('nonce',''))
        + '" data-auto_prompt="false"></div><div class="g_id_signin" data-type="standard" data-text="signin" data-size="large" data-theme="outline"></div>'
        if account_config.get('client_id') else '<button class="quiet" disabled title="Google sign-in is not configured">Sign In</button>')
    script = '<script src="/static/log.js" defer></script>' if page == 'log' else ''
    script += '<script src="/static/account.js" defer></script>'
    if account_config.get('client_id'):
        script += '<script src="https://accounts.google.com/gsi/client" defer></script>'
    if page == 'profile' and account_config.get('maps_key'):
        maps_query = urlencode({'key':account_config['maps_key'], 'loading':'async', 'libraries':'places',
                                'v':'weekly', 'callback':'initAddressAutocomplete'})
        script += '<script src="/static/address.js" defer></script><script id="google-maps-script" src="https://maps.googleapis.com/maps/api/js?' + _e(maps_query) + '" defer></script>'
    if page == 'profile' and account_config.get('stripe_key'):
        script += '<script src="https://js.stripe.com/v3/" defer></script><script src="/static/payment.js" defer></script>'
    meta = '<meta name="csrf-token" content="' + _e(csrf_token) + '"><meta name="google-client-id" content="' + _e(account_config.get('client_id','')) + '">'
    return '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' + meta + '<title>' + _e(title) + ' · Reservation Lab</title><style>' + CSS + '</style>' + script + '</head><body><header><a class="brand" href="/home"><span class="brand-mark">R</span>Reservation Lab</a><nav>' + nav + '</nav><div class="account-actions">' + account_button + '</div></header><main><div class="hero"><p class="eyebrow">' + _e(eyebrow) + '</p><h1>' + _e(heading) + '</h1><p>' + _e(subtitle) + '</p></div>' + (f'<aside class="notice"><p>{_e(notice)}</p></aside>' if notice else '') + '<p id="account-status" role="status" aria-live="polite"></p>' + content + '</main><footer>Local learning project · Simulated reservation provider · No real purchases</footer></body></html>'


CSS = files('reservation_lab').joinpath('static/app.css').read_text(encoding='utf-8')
