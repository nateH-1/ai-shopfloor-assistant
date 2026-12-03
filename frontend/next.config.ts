import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: process.env.DOCKER_STANDALONE === "1" ? "standalone" : undefined,
  serverExternalPackages: ["dictionary-en", "nspell"],
  outputFileTracingIncludes: {
    "/api/chat/spelling": ["./node_modules/dictionary-en/index.aff", "./node_modules/dictionary-en/index.dic"],
  },
  async rewrites() {
    const backend = (process.env.FLASK_URL ?? "http://localhost:5000").replace(/\/$/, "");
    return [
      { source: "/users/session", destination: `${backend}/users/session` },
      { source: "/users/register", destination: `${backend}/users/register` },
      { source: "/users/login", destination: `${backend}/users/login` },
      { source: "/users/logout", destination: `${backend}/users/logout` },
      { source: "/users/theme", destination: `${backend}/users/theme` },
      { source: "/roles/permissions", destination: `${backend}/roles/permissions` },
      { source: "/users", destination: `${backend}/users` },
      { source: "/users/verify", destination: `${backend}/users/verify` },
      { source: "/users/delete", destination: `${backend}/users/delete` },
      { source: "/users/change-role", destination: `${backend}/users/change-role` },
      { source: "/users/verification-status", destination: `${backend}/users/verification-status`},
      { source: "/guest/status", destination: `${backend}/guest/status` },
      { source: "/guest/enable", destination: `${backend}/guest/enable` },
    ];
  },
};

export default nextConfig;

