/* Google hosts the sign-in UI; only our opaque session lives in a cookie. */
async function accountPost(path, data) {
  const response = await fetch(path, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]').content},
    body: JSON.stringify(data),
    credentials: 'same-origin'
  });
  if (!response.ok) throw new Error(await response.text());
  return response;
}

window.onGoogleSignIn = async ({credential}) => {
  try {
    await accountPost('/auth/google', {credential});
    window.location.assign('/profile');
  } catch (error) {
    document.getElementById('account-status').textContent = error.message;
  }
};

const importButton = document.getElementById('google-contact-import');
if (importButton) importButton.addEventListener('click', () => {
  const status = document.getElementById('account-status');
  if (!window.google?.accounts?.oauth2) {
    status.textContent = 'Google has not loaded. Please try again.';
    return;
  }
  const client = google.accounts.oauth2.initTokenClient({
    client_id: document.querySelector('meta[name="google-client-id"]').content,
    scope: 'openid https://www.googleapis.com/auth/user.phonenumbers.read https://www.googleapis.com/auth/user.addresses.read',
    login_hint: importButton.dataset.googleSub,
    error_callback: () => { status.textContent = 'Google import was closed. You can also enter your details below.'; },
    callback: async (result) => {
      if (result.error) { status.textContent = 'Permission was not granted. You can enter your details below.'; return; }
      try {
        const response = await accountPost('/profile/google', {access_token: result.access_token});
        const {imported} = await response.json();
        if (imported) window.location.reload();
        else status.textContent = 'Google did not return a phone number or address. Please enter them below.';
      } catch (error) { status.textContent = error.message; }
    }
  });
  client.requestAccessToken();
});
