/** Every route of the application, in one place. */
export const paths = {
  home: '/',
  login: '/login',
  loginMfa: '/login/mfa',
  forcedPassword: '/forced/password',
  forcedMfa: '/forced/mfa',
  sessions: '/sessioni',
  resources: '/risorse',
  entities: '/entita',
  models: '/modelli',
  team: '/team',
  status: '/stato',
  statusConsole: '/stato/console',
  statusFeedback: '/stato/riscontri',
  statusEvaluation: '/stato/valutazione',
  account: '/account',
  notifications: '/notifiche',
} as const;

export type AppPath = (typeof paths)[keyof typeof paths];
