import { Routes } from '@angular/router';
import { authGuard, guestGuard } from './core/auth';
import { ShellComponent } from './shell.component';
import { HomeComponent } from './pages/public/home.component';

const auth = () => import('./pages/public/auth-pages.component');
const legal = () => import('./pages/public/legal.component').then(m => m.LegalComponent);

export const routes: Routes = [
  // Public pages
  { path: '', pathMatch: 'full', component: HomeComponent, title: 'LOJOB – automatic job applications' },
  { path: 'login', canActivate: [guestGuard], title: 'Log in – LOJOB', loadComponent: () => auth().then(m => m.LoginComponent) },
  { path: 'signup', canActivate: [guestGuard], title: 'Sign up – LOJOB', loadComponent: () => auth().then(m => m.SignupComponent) },
  { path: 'forgot-password', title: 'Forgot password – LOJOB', loadComponent: () => auth().then(m => m.ForgotPasswordComponent) },
  { path: 'reset-password', title: 'New password – LOJOB', loadComponent: () => auth().then(m => m.ResetPasswordComponent) },
  { path: 'verify-email', title: 'Confirm email – LOJOB', loadComponent: () => auth().then(m => m.VerifyEmailComponent) },
  { path: 'privacy', title: 'Privacy Policy – LOJOB', data: { page: 'privacy' }, loadComponent: legal },
  { path: 'terms', title: 'Terms of Use – LOJOB', data: { page: 'terms' }, loadComponent: legal },

  // Signed-in app
  {
    path: '', component: ShellComponent, canActivate: [authGuard], title: 'LOJOB',
    children: [
      { path: 'setup', loadComponent: () => import('./pages/setup.component').then(m => m.SetupComponent) },
      { path: 'dashboard', loadComponent: () => import('./pages/dashboard.component').then(m => m.DashboardComponent) },
      { path: 'jobs', loadComponent: () => import('./pages/jobs.component').then(m => m.JobsComponent) },
      { path: 'jobs/:id', loadComponent: () => import('./pages/job-detail.component').then(m => m.JobDetailComponent) },
      { path: 'applications', loadComponent: () => import('./pages/applications.component').then(m => m.ApplicationsComponent) },
      { path: 'profile', loadComponent: () => import('./pages/profile.component').then(m => m.ProfileComponent) },
      { path: 'resumes', loadComponent: () => import('./pages/resumes.component').then(m => m.ResumesComponent) },
      { path: 'answers', loadComponent: () => import('./pages/answers.component').then(m => m.AnswersComponent) },
      { path: 'preferences', loadComponent: () => import('./pages/preferences.component').then(m => m.PreferencesComponent) },
      { path: 'settings', loadComponent: () => import('./pages/settings.component').then(m => m.SettingsComponent) },
      { path: 'integrations', loadComponent: () => import('./pages/integrations.component').then(m => m.IntegrationsComponent) },
      { path: 'notifications', loadComponent: () => import('./pages/notifications.component').then(m => m.NotificationsComponent) },
      { path: 'history', loadComponent: () => import('./pages/history.component').then(m => m.HistoryComponent) },
      { path: 'account', loadComponent: () => import('./pages/account.component').then(m => m.AccountComponent) },
      { path: 'admin', loadComponent: () => import('./pages/admin.component').then(m => m.AdminComponent) },
    ],
  },
  { path: '**', redirectTo: '' },
];
