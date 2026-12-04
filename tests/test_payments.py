"""Stripe boundary tests: no real charges or network calls."""
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from reservation_lab.db.storage import Store


class PaymentTests(unittest.TestCase):
    def setUp(self):
        from reservation_lab.payments import Payments
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name + '/lab.sqlite')
        self.user = {'id':'google_ada','name':'Ada','email':'ada@example.test'}
        self.store.put('accounts',self.user)
        self.env = patch.dict('os.environ',{'STRIPE_SECRET_KEY':'sk_test_fake', 'STRIPE_PUBLISHABLE_KEY':'pk_test_fake'})
        self.env.start()
        self.payments = Payments(self.store)
        self.api = MagicMock()
        self.payments.client = self.api
        self.api.v1.customers.create.return_value = {'id':'cus_ada'}
        self.api.v1.setup_intents.create.return_value = {'id':'seti_ada','client_secret':'seti_ada_secret_private','status':'requires_payment_method'}

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def start(self):
        return self.payments.start(self.user)

    def intent(self, **changes):
        return dict({'id':'seti_ada','status':'succeeded','customer':'cus_ada','metadata':{'user_id':self.user['id']},
            'payment_method':{'id':'pm_ada','customer':'cus_ada','type':'card',
                'card':{'wallet':{'type':'apple_pay'},'brand':'visa','last4':'4242','exp_month':12,'exp_year':2030}}},**changes)

    def test_setup_has_customer_and_does_not_create_charge(self):
        result = self.start()
        self.assertEqual(result,{'client_secret':'seti_ada_secret_private'})
        params = self.api.v1.setup_intents.create.call_args.args[0]
        self.assertEqual(params['customer'],'cus_ada')
        self.assertEqual(params['payment_method_types'],['card'])
        self.assertEqual(params['usage'],'on_session')
        self.api.v1.payment_intents.create.assert_not_called()
        self.api.v1.charges.create.assert_not_called()
        self.assertEqual(self.store.list('payment_methods'),[])

    def test_completion_retrieves_server_owned_intent_and_saves_only_metadata(self):
        self.start()
        self.api.v1.setup_intents.retrieve.return_value = self.intent()
        self.payments.finish(self.user)
        self.api.v1.setup_intents.retrieve.assert_called_once_with('seti_ada',{'expand':['payment_method']})
        method = self.store.list('payment_methods')[0]
        self.assertEqual(method['id'],'pm_ada')
        self.assertEqual(method['wallet'],'apple_pay')
        self.assertEqual(method['user_id'],self.user['id'])
        self.assertNotIn('client_secret',str(method))
        self.payments.finish(self.user)  # Safe repeat after an interrupted browser response.
        self.assertEqual(len(self.store.list('payment_methods')),1)

    def test_incomplete_wrong_customer_or_other_wallet_is_never_saved(self):
        self.start()
        invalid = [self.intent(status='requires_action'),self.intent(customer='cus_other'),
            self.intent(metadata={'user_id':'google_other'}),
            self.intent(payment_method={'id':'pm_other','customer':'cus_ada','type':'card','card':{'wallet':{'type':'google_pay'}}})]
        for intent in invalid:
            with self.subTest(intent=intent):
                self.api.v1.setup_intents.retrieve.return_value = intent
                with self.assertRaises(ValueError):
                    self.payments.finish(self.user)
                self.assertEqual(self.store.list('payment_methods'),[])

    def test_another_account_cannot_finish_pending_setup(self):
        self.start()
        other = {'id':'google_other','email':'other@example.test','name':'Other'}
        self.store.put('accounts',other)
        with self.assertRaises(ValueError):
            self.payments.finish(other)
        self.api.v1.setup_intents.retrieve.assert_not_called()


if __name__ == '__main__':
    unittest.main()
