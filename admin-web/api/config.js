// Vercel serverless function: GET /api/config
// Returns ONLY the public Supabase URL and publishable (anon) key from Vercel env vars.
// Never put the service_role / secret key here: this response is readable by anyone.
module.exports = (req, res) => {
  const url = process.env.SUPABASE_URL || '';
  const key = process.env.SUPABASE_PUBLISHABLE_KEY || '';
  res.setHeader('Cache-Control', 'no-store');
  res.status(200).json({
    configured: Boolean(url && key),
    SUPABASE_URL: url,
    SUPABASE_PUBLISHABLE_KEY: key,
  });
};
