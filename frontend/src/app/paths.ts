/** Every route of the application, in one place. */
export const paths = {
  home: '/',
  login: '/login',
  loginMfa: '/login/mfa',
  forcedPassword: '/forced/password',
  forcedMfa: '/forced/mfa',
  sessions: '/sessioni',
  resources: '/risorse',
  resourcesTlp: '/risorse/politica-tlp',
  resourcesReviews: '/risorse/revisioni',
  sessionTemplates: '/sessioni/modelli',
  entities: '/entita',
  models: '/modelli',
  team: '/team',
  status: '/stato',
  statusConsole: '/stato/console',
  statusFeedback: '/stato/riscontri',
  statusEvaluation: '/stato/valutazione',
  statusUsage: '/stato/consumi',
  statusSettings: '/stato/impostazioni',
  statusTools: '/stato/strumenti',
  profileUsage: '/profilo/consumi',
  profileKeys: '/profilo/chiavi',
  account: '/account',
  notifications: '/notifiche',
} as const;

export type AppPath = (typeof paths)[keyof typeof paths];
