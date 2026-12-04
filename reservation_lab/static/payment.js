/* Stripe owns the Apple Pay sheet and card data. SetupIntents do not charge. */
const setupForm = document.getElementById('apple-pay-setup');
const paymentStatus = document.getElementById('payment-status');
const stripe = Stripe(setupForm.dataset.publishableKey);
let expressCheckout;

// Stripe can return after authentication, or the browser can lose the final
// response. Reconcile only the server-owned intent; URL values confer no trust.
const returnedFromStripe = new URLSearchParams(window.location.search).has('setup_intent');
if (returnedFromStripe) window.history.replaceState(null, '', '/profile');
if (document.getElementById('payment-pending').value === 'true') {
  accountPost('/profile/payment/complete', {}).then(() => window.location.replace('/profile'))
    .catch(() => { if (returnedFromStripe) paymentStatus.textContent = 'Apple Pay setup is pending. Please try again.'; });
}

setupForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const button = setupForm.querySelector('button');
  button.disabled = true;
  paymentStatus.textContent = 'Preparing Apple Pay…';
  try {
    const response = await accountPost('/profile/payment/setup', {consent: true});
    const {client_secret: clientSecret} = await response.json();
    if (expressCheckout) expressCheckout.destroy();
    const elements = stripe.elements({clientSecret, currency: 'usd'});
    expressCheckout = elements.create('expressCheckout', {
      paymentMethods: {applePay: 'auto', googlePay: 'never', link: 'never', paypal: 'never', amazonPay: 'never', klarna: 'never'},
      buttonType: {applePay: 'plain'}
    });
    expressCheckout.on('ready', ({availablePaymentMethods}) => {
      paymentStatus.textContent = availablePaymentMethods?.applePay
        ? 'Choose Apple Pay below to save your payment method. No charge now.'
        : 'Apple Pay is unavailable here. Use a supported browser with Apple Wallet on a registered HTTPS domain.';
    });
    expressCheckout.on('loaderror', () => { paymentStatus.textContent = 'Apple Pay could not load. Please try again.'; });
    expressCheckout.on('confirm', async () => {
      try {
        const {error: submitError} = await elements.submit();
        if (submitError) throw new Error(submitError.message);
        const {error} = await stripe.confirmSetup({
          elements, clientSecret,
          confirmParams: {return_url: window.location.origin + '/profile'},
          redirect: 'if_required'
        });
        if (error) throw new Error(error.message);
        await accountPost('/profile/payment/complete', {});
        window.location.reload();
      } catch (error) { paymentStatus.textContent = error.message; }
    });
    expressCheckout.mount('#apple-pay-element');
  } catch (error) { paymentStatus.textContent = error.message; }
  finally { button.disabled = false; }
});
