/* External Google responses are fixtures; execute the actual browser script. */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const contactScopes = 'https://www.googleapis.com/auth/user.phonenumbers.read https://www.googleapis.com/auth/user.addresses.read';

function page(importDetails) {
  const state = {posts: [], destination: null};
  const status = {textContent: ''};
  const importStatus = {textContent: ''};
  const profile = {elements: {name: {value: 'Unsaved name'}, phone: {value: ''}, address: {value: ''}}};
  const importButton = importDetails && {dataset: {googleSub: 'fixture-user'}, addEventListener(event, handler) { state.clickImport = handler; }};
  const google = {accounts: {oauth2: {initTokenClient(options) { state.authorization = options; return {requestAccessToken(options) { state.tokenOptions = options; }}; }}}};
  const context = {
    window: {google, location: {assign(url) { state.destination = url; }}}, google,
    document: {
      querySelector(selector) { return selector.startsWith('form') ? profile : {content: 'fixture-config'}; },
      getElementById(id) { return {'account-status': status, 'google-contact-status': importStatus, 'google-contact-import': importButton}[id] || null; }
    },
    async fetch(url, options) {
      state.posts.push({url, data: JSON.parse(options.body)});
      return {ok: true, async json() { return {imported: !!Object.keys(importDetails || {}).length, details: importDetails}; }};
    }
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../reservation_lab/static/account.js'), 'utf8'), context);
  return {state, profile, status, importStatus, callback: context.window.onGoogleSignIn};
}

test('Google callback submits the credential and navigates to the profile', async () => {
  const {state, callback} = page();
  await callback({credential: 'google-signed-id-token'});
  assert.deepEqual(state.posts, [{url: '/auth/google', data: {credential: 'google-signed-id-token'}}]);
  assert.equal(state.destination, '/profile');
});

test('a missing Google credential displays a retry message', async () => {
  const {state, status, callback} = page();
  await callback({});
  assert.equal(state.posts.length, 0);
  assert.match(status.textContent, /try again/i);
});

test('contact consent requests phone/address and fills saved details without losing other edits', async () => {
  const {state, profile, importStatus} = page({phone: '+15551234567', address: '123 Main St'});
  state.clickImport();
  assert.match(state.authorization.scope, /user.phonenumbers.read/);
  assert.match(state.authorization.scope, /user.addresses.read/);
  assert.equal(state.tokenOptions.prompt, 'consent');
  await state.authorization.callback({access_token: 'short-lived-google-token', scope: contactScopes});
  assert.equal(profile.elements.phone.value, '+15551234567');
  assert.equal(profile.elements.address.value, '123 Main St');
  assert.equal(profile.elements.name.value, 'Unsaved name');
  assert.match(importStatus.textContent, /imported and saved/);
});

test('contact consent explains missing data when Google returns only a phone number', async () => {
  const {state, importStatus} = page({phone: '+15551234567'});
  state.clickImport();
  await state.authorization.callback({access_token: 'short-lived-google-token', scope: contactScopes});
  assert.match(importStatus.textContent, /did not return your address/);
});

test('partial Google consent imports only permitted fields', async () => {
  const {state, profile, importStatus} = page({phone: '+15551234567'});
  state.clickImport();
  await state.authorization.callback({access_token: 'short-lived-google-token', scope: contactScopes.split(' ')[0]});
  assert.deepEqual(state.posts[0].data.fields, ['phone']);
  assert.equal(profile.elements.phone.value, '+15551234567');
  assert.match(importStatus.textContent, /address permission/i);
});

test('declined contact permissions explain why fields cannot be filled', async () => {
  const {state, importStatus} = page({});
  state.clickImport();
  await state.authorization.callback({access_token: 'short-lived-google-token', scope: 'openid'});
  assert.equal(state.posts.length, 0);
  assert.match(importStatus.textContent, /allow.*phone.*address/i);
});
