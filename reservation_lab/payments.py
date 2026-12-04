"""Save Apple Pay with Stripe SetupIntents. Never create charges here."""
import os

from .accounts import ProviderUnavailable


class Payments:
    def __init__(self, store):
        self.store = store
        self.publishable_key = os.environ.get('STRIPE_PUBLISHABLE_KEY', '').strip()
        secret = os.environ.get('STRIPE_SECRET_KEY', '').strip()
        self.client = None
        if secret and self.publishable_key:
            from stripe import StripeClient
            self.client = StripeClient(secret)

    @property
    def configured(self):
        return self.client is not None

    def _ready(self):
        if not self.configured:
            raise ProviderUnavailable('Apple Pay has not been configured yet.')

    def start(self, user):
        self._ready()
        # Network calls stay outside SQLite write transactions. Stripe's stable
        # idempotency keys protect concurrent requests and lost responses.
        current = self.store.get('accounts', user['id'])
        customer_id = current.get('stripe_customer_id')
        if not customer_id:
            customer = self.client.v1.customers.create(
                {'name':current['name'], 'email':current['email'], 'metadata':{'user_id':current['id']}},
                {'idempotency_key':'profile-customer-' + current['id']})
            customer_id = customer['id']
        pending = current.get('stripe_setup_intent_id')
        intent = self.client.v1.setup_intents.retrieve(pending) if pending else None
        if not intent or intent['status'] in {'succeeded', 'canceled'}:
            intent = self.client.v1.setup_intents.create({
                'customer':customer_id, 'payment_method_types':['card'], 'usage':'on_session',
                'metadata':{'user_id':current['id']}},
                {'idempotency_key':'profile-setup-' + current['id'] + '-' + (pending or 'first')})
        with self.store.transaction() as conn:
            latest = self.store.get('accounts', user['id'], conn)
            latest.update(stripe_customer_id=customer_id, stripe_setup_intent_id=intent['id'],
                          payment_consent_at=self.store.clock())
            self.store.put('accounts', latest, conn)
        return {'client_secret':intent['client_secret']}

    def finish(self, user):
        self._ready()
        current = self.store.get('accounts', user['id'])
        pending = current.get('stripe_setup_intent_id')
        if not pending:
            raise ValueError('No Apple Pay setup is pending for this profile.')
        intent = self.client.v1.setup_intents.retrieve(pending, {'expand':['payment_method']})
        if (intent['status'] != 'succeeded' or intent['customer'] != current.get('stripe_customer_id')
                or intent.get('metadata', {}).get('user_id') != current['id']):
            raise ValueError('Apple Pay setup has not been confirmed for this profile.')
        method = intent.get('payment_method')
        card = method.get('card', {}) if isinstance(method, dict) or hasattr(method, 'get') else {}
        if (not card or (card.get('wallet') or {}).get('type') != 'apple_pay'
                or method.get('customer') != current['stripe_customer_id']):
            raise ValueError('A confirmed Apple Pay payment method is required.')
        record = {'id':method['id'], 'user_id':current['id'], 'provider':'stripe', 'wallet':'apple_pay',
                  'brand':card['brand'], 'last4':card['last4'], 'exp_month':card['exp_month'],
                  'exp_year':card['exp_year'], 'saved_at':self.store.clock()}
        with self.store.transaction() as conn:
            self.store.put('payment_methods', record, conn)
            latest = self.store.get('accounts', current['id'], conn)
            latest['stripe_setup_completed_id'] = pending
            self.store.put('accounts', latest, conn)
        return record

    def methods(self, user):
        return [method for method in self.store.list('payment_methods') if method['user_id'] == user['id']]
