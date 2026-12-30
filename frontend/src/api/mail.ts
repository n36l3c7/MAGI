import { api } from './client';

export type MailSecurity = 'starttls' | 'tls' | 'none';

export interface MailSettings {
  enabled: boolean;
  host: string;
  port: number;
  security: MailSecurity;
  allow_insecure: boolean;
  username: string | null;
  has_password: boolean;
  from_address: string;
  from_name: string;
  timeout_seconds: number;
  /** `MAGI_PUBLIC_URL` is set: without it no link can be mailed. */
  public_url_set: boolean;
  recovery_available: boolean;
}

export type MailPatch = Partial<
  Omit<MailSettings, 'has_password' | 'public_url_set' | 'recovery_available'>
> & { password?: string };

/** The caller's own proof of identity: their code, or their password. */
export type MailIdentity = { current_password?: string; mfa_code?: string };

export interface MailCheck {
  name: string;
  ok: boolean;
  error: string | null;
  /** The server's own text: untrusted. */
  reply: string | null;
}

export interface MailTest {
  ok: boolean;
  checks: MailCheck[];
  recovery_available: boolean;
}

export const mailApi = {
  get: (o?: { signal?: AbortSignal }) =>
    api.get<MailSettings>('/settings/mail', undefined, o?.signal ? { signal: o.signal } : {}),
  update: (body: MailPatch & MailIdentity) => api.put<MailSettings>('/settings/mail', body),
  removePassword: (identity: MailIdentity) =>
    api.delete('/settings/mail/password', undefined, { body: identity }),
  test: (to: string, identity: MailIdentity) =>
    api.post<MailTest>('/settings/mail/test', { to, ...identity }),
};
