/* Google's Places widget owns the dropdown and keyboard interaction. */
const addressInput = document.getElementById('profile-address');
const addressStatus = document.getElementById('address-status');
let addressWidget;
let addressUnavailable = false;

function addressFallback() {
  addressUnavailable = true;
  if (addressWidget) {
    if (addressWidget.value) addressInput.value = addressWidget.value;
    addressWidget.replaceWith(addressInput);
    addressWidget = null;
  }
  addressStatus.textContent = 'Address suggestions are unavailable. You can enter your address manually.';
}

window.gm_authFailure = addressFallback;
document.getElementById('google-maps-script').addEventListener('error', addressFallback);
window.initAddressAutocomplete = async () => {
  try {
    const {PlaceAutocompleteElement} = await google.maps.importLibrary('places');
    if (addressUnavailable || addressWidget) return;
    const widget = new PlaceAutocompleteElement({
      name: 'address', value: addressInput.value, maxlength: 1000,
      placeholder: 'Start typing your address'
    });
    widget.id = addressInput.id;
    widget.addEventListener('input', () => { addressInput.value = widget.value; });
    widget.addEventListener('gmp-error', addressFallback);
    widget.addEventListener('gmp-select', async ({placePrediction}) => {
      const selectedText = widget.value;
      try {
        const place = placePrediction.toPlace();
        await place.fetchFields({fields: ['formattedAddress']});
        if (addressWidget === widget && widget.value === selectedText && place.formattedAddress) {
          widget.value = place.formattedAddress;
        }
      } catch {
        addressStatus.textContent = 'Could not format this suggestion. You can still edit and save the address.';
      }
    });
    addressWidget = widget;
    addressInput.replaceWith(widget);
    widget.value = addressInput.value;
  } catch {
    addressFallback();
  }
};
