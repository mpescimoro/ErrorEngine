// The session cookie is Secure: over http://, localhost excepted, the browser drops it at once. The notice is on
// the page only where ERRORENGINE_HTTPS is true
if (!window.isSecureContext) document.getElementById('httpsOnly')?.classList.remove('hidden');

// A form was being typed when the session ended (draft, in app.js): after the sign-in, back to its page
const draft = JSON.parse(sessionStorage.getItem('draft'));
if (draft) {
    document.getElementById('draftKept').classList.remove('hidden');
    document.querySelector('[name="next"]').value = draft.page;
}
