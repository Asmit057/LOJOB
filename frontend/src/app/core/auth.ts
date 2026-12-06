import { HttpErrorResponse, HttpInterceptorFn } from '@angular/common/http';
import { Injectable, inject, signal } from '@angular/core';
import { CanActivateFn, Router } from '@angular/router';
import { catchError, tap, throwError } from 'rxjs';
import { ApiService } from './api.service';

const KEY = 'lojob.tokens';
const OLD_KEY = 'joblo.tokens'; // before the rename: read once so nobody is signed out

export interface Tokens { access_token: string; refresh_token: string; }
export interface Me {
  id: string; email: string; email_verified: boolean; is_admin: boolean; created_at: string;
  last_login_at: string | null; terms_accepted_at: string | null;
}

/** Requests where a 401 means "wrong password", not "your session ended". */
const CREDENTIAL_URLS = ['/auth/login', '/auth/token', '/auth/register', '/auth/refresh'];

@Injectable({ providedIn: 'root' })
export class AuthService {
  private api = inject(ApiService);
  private router = inject(Router);
  readonly loggedIn = signal<boolean>(!!this.tokens());
  /** The signed-in account (loaded by the app shell). */
  readonly me = signal<Me | null>(null);

  tokens(): Tokens | null {
    try { return JSON.parse(localStorage.getItem(KEY) || localStorage.getItem(OLD_KEY) || 'null'); } catch { return null; }
  }
  accessToken(): string | null { return this.tokens()?.access_token ?? null; }

  login(email: string, password: string) {
    return this.api.post<Tokens>('/auth/login', { email, password }).pipe(tap(t => this.store(t)));
  }
  register(email: string, password: string, full_name: string, accept_terms: boolean) {
    return this.api.post('/auth/register', { email, password, full_name, accept_terms });
  }
  loadMe(): void { this.api.get<Me>('/users/me').subscribe(m => this.me.set(m)); }
  logout(): void {
    localStorage.removeItem(KEY);
    localStorage.removeItem(OLD_KEY);
    this.loggedIn.set(false);
    this.me.set(null);
    this.router.navigateByUrl('/login');
  }
  /** Save new tokens (after sign-in or a password change). */
  store(t: Tokens): void {
    localStorage.setItem(KEY, JSON.stringify({ access_token: t.access_token, refresh_token: t.refresh_token }));
    this.loggedIn.set(true);
  }
}

export const authInterceptor: HttpInterceptorFn = (req, next) => {
  const auth = inject(AuthService);
  const token = auth.accessToken();
  const credentials = CREDENTIAL_URLS.some(u => req.url.endsWith(u));
  const authed = token && !credentials ? req.clone({ setHeaders: { Authorization: `Bearer ${token}` } }) : req;
  return next(authed).pipe(catchError((err: HttpErrorResponse) => {
    if (err.status === 401 && !credentials && auth.loggedIn()) auth.logout();
    return throwError(() => err);
  }));
};

/** Signed-in pages: send guests to log in, then back to where they were going. */
export const authGuard: CanActivateFn = (_route, state) => {
  const auth = inject(AuthService);
  return auth.loggedIn() ? true : inject(Router).createUrlTree(['/login'], { queryParams: { next: state.url } });
};

/** Log in / sign up pages: people who are already signed in go straight to their dashboard. */
export const guestGuard: CanActivateFn = () => {
  const auth = inject(AuthService);
  return auth.loggedIn() ? inject(Router).createUrlTree(['/dashboard']) : true;
};
