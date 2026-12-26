// The session cookie is Secure: over http://, localhost excepted, the browser drops it at once. The notice is on
// the page only where ERRORENGINE_HTTPS is true
if (!window.isSecureContext) document.getElementById('httpsOnly')?.classList.remove('hidden');
