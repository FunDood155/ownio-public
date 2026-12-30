// Public informational site only. No API origin or secret is configured here.
export function tailnetOrigin(value: string | undefined): string {
  if (!value || !/^https:\/\/(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.){2,}ts\.net$/.test(value))
    throw new Error("A canonical HTTPS Tailscale device name is required for the public site.");
  return value;
}
