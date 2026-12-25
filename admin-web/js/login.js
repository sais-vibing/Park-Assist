import { connect, isLocalhost, PREVIEW_KEY } from './supa.js';

const $ = (id) => document.getElementById(id);
const msg = (text, kind = 'error') => { $('msg').hidden = !text; $('msg').textContent = text || ''; $('msg').dataset.kind = kind; };

// Never let the browser do a default GET submit (it would put the password in the URL).
$('loginForm').addEventListener('submit', (e) => e.preventDefault());

const db = await connect();

if (!db) {
  // No Supabase config: the form cannot work. Offer the sample-data preview on localhost only.
  $('submit').disabled = true;
  msg(isLocalhost
    ? 'Supabase keys are not set yet, so sign-in is off. You can open the local UI preview below.'
    : 'Sign-in is not configured for this deployment yet. Ask the project owner to set SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY.', 'info');
  if (isLocalhost) {
    $('previewBtn').hidden = false;
    $('previewBtn').addEventListener('click', () => {
      sessionStorage.setItem(PREVIEW_KEY, '1');
      location.href = 'dashboard.html';
    });
  }
} else {
  $('loginForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const email = $('email').value.trim();
    const password = $('password').value;
    if (!email || !password) return msg('Enter your email and password.');
    $('submit').disabled = true;
    $('submit').textContent = 'Signing in…';
    const { error } = await db.auth.signInWithPassword({ email, password }).catch((e) => ({ error: e }));
    if (error) {
      msg(error.message === 'Invalid login credentials' ? 'That email and password do not match an operator account.' : error.message);
      $('submit').disabled = false;
      $('submit').textContent = 'Sign in';
      return;
    }
    location.replace('dashboard.html');
  });

  const signedIn = await db.auth.getSession().then(({ data }) => data.session, () => null); // no answer: show the form
  if (signedIn) location.replace('dashboard.html');
}
