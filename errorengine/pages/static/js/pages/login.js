// This notice is on the page only with ERRORENGINE_HTTPS=true, when the session cookie is Secure: over http://, except
// on localhost, the browser drops it at once
if (!window.isSecureContext) document.getElementById('httpsOnly')?.classList.remove('hidden');

// A form was being typed when the session ended (draft, in app.js): the sign-in goes back to its page
const draft = JSON.parse(sessionStorage.getItem('draft'));
if (draft) {
    document.getElementById('draftKept').classList.remove('hidden');
    document.querySelector('[name="next"]').value = draft.page;
}
