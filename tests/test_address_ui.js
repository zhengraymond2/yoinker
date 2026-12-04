/* Google hosts the dropdown; exercise our profile/form integration. */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function page() {
  const state = {current: null, widgets: []};
  const status = {textContent: ''};
  const input = {id: 'profile-address', name: 'address', value: 'Saved address',
    replaceWith(element) { state.current = element; }};
  state.current = input;
  const script = {addEventListener(type, handler) { state[type] = handler; }};
  class Widget {
    constructor(options) { Object.assign(this, options); this.handlers = {}; state.widgets.push(this); }
    addEventListener(type, handler) { this.handlers[type] = handler; }
    replaceWith(element) { state.current = element; }
  }
  const google = {maps: {async importLibrary(name) { assert.equal(name, 'places'); return {PlaceAutocompleteElement: Widget}; }}};
  const context = {window: {}, google, document: {getElementById(id) {
    return {'profile-address': input, 'address-status': status, 'google-maps-script': script}[id] || null;
  }}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../reservation_lab/static/address.js'), 'utf8'), context);
  return {state, status, input, window: context.window};
}

test('official Places widget preserves the saved address and form field name', async () => {
  const {state, window} = page();
  await window.initAddressAutocomplete();
  assert.equal(state.current.name, 'address');
  assert.equal(state.current.id, 'profile-address');
  assert.equal(state.current.value, 'Saved address');
  assert.equal(state.current.maxlength, 1000);
});

test('selecting a suggestion uses its formatted address and requests only that field', async () => {
  const {state, window} = page();
  await window.initAddressAutocomplete();
  const widget = state.current;
  widget.value = 'Selected prediction';
  const place = {formattedAddress: '123 Main St, Oakland, CA', async fetchFields({fields}) {
    assert.equal(fields.join(','), 'formattedAddress');
  }};
  await widget.handlers['gmp-select']({placePrediction: {toPlace() { return place; }}});
  assert.equal(widget.value, place.formattedAddress);
});

test('failed Google authentication restores an editable field with the latest address', async () => {
  const {state, input, status, window} = page();
  await window.initAddressAutocomplete();
  state.current.value = 'Address typed before an API error';
  window.gm_authFailure();
  assert.equal(state.current, input);
  assert.equal(input.value, 'Address typed before an API error');
  assert.match(status.textContent, /enter.*manually/i);
});

test('Maps script failure keeps the existing address usable', () => {
  const {state, input, status} = page();
  state.error();
  assert.equal(state.current, input);
  assert.equal(input.value, 'Saved address');
  assert.match(status.textContent, /manually/i);
});

test('an API error before widget initialization does not erase a saved address', async () => {
  const {state, input, window} = page();
  await window.initAddressAutocomplete();
  state.current.value = '';
  window.gm_authFailure();
  assert.equal(input.value, 'Saved address');
});

test('a user can deliberately clear an address before a widget error', async () => {
  const {state, input, window} = page();
  await window.initAddressAutocomplete();
  state.current.value = '';
  state.current.handlers.input();
  window.gm_authFailure();
  assert.equal(input.value, '');
});

test('late place details do not overwrite an address the user has since edited', async () => {
  const {state, window} = page();
  await window.initAddressAutocomplete();
  const widget = state.current;
  widget.value = 'Prediction';
  let finish;
  const place = {formattedAddress: 'Stale selection', fetchFields() { return new Promise(resolve => { finish = resolve; }); }};
  const pending = widget.handlers['gmp-select']({placePrediction: {toPlace() { return place; }}});
  widget.value = 'My newer address';
  finish();
  await pending;
  assert.equal(widget.value, 'My newer address');
});
