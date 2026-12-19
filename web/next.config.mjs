/** @type {import('next').NextConfig} */
const isStaticExport = process.env.NEXT_OUTPUT === 'export';

const nextConfig = {
  // The PWA is exported as static files and served by the FastAPI process.
  ...(isStaticExport ? { output: 'export', distDir: 'out' } : {}),
  images: { unoptimized: true },
  trailingSlash: false,
  reactStrictMode: true,
  // Rewrites only apply to the dev server: during a static export the API
  // is served from the same origin as the bundle.
  ...(isStaticExport
    ? {}
    : {
        async rewrites() {
          return [
            { source: '/api/:path*', destination: 'http://127.0.0.1:8000/api/:path*' },
            { source: '/download/:path*', destination: 'http://127.0.0.1:8000/download/:path*' },
          ];
        },
      }),
};

export default nextConfig;
