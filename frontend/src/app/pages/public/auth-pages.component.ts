import { Component, inject, OnInit, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { MatButtonModule } from '@angular/material/button';
import { MatCardModule } from '@angular/material/card';
import { MatCheckboxModule } from '@angular/material/checkbox';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatIconModule } from '@angular/material/icon';
import { MatInputModule } from '@angular/material/input';
import { ApiService, errorText } from '../../core/api.service';
import { AuthService } from '../../core/auth';
import { Notify } from '../../core/ui';
import { PublicLayoutComponent } from './public-layout.component';

const AUTH_UI = [FormsModule, RouterLink, MatButtonModule, MatCardModule, MatCheckboxModule, MatFormFieldModule,
  MatIconModule, MatInputModule, PublicLayoutComponent];

const CARD_STYLES = `
  mat-card { padding: 28px 26px 22px; }
  h1 { margin: 0 0 6px; font-size: 24px; }
  .sub { margin: 0 0 22px; color: var(--jb-muted); }
  form { display: flex; flex-direction: column; gap: 6px; }
  .submit { height: 46px; margin-top: 8px; font-size: 15px; }
  .row { display: flex; justify-content: space-between; align-items: center; font-size: 13.5px; margin: -2px 0 4px; }
  .switch { text-align: center; margin: 20px 0 0; color: var(--jb-muted); font-size: 14px; }
  .error { color: var(--jb-bad); background: var(--jb-bad-soft); border-radius: 8px; padding: 10px 12px; margin: 0 0 14px; font-size: 14px; }
  .done { color: #067647; background: var(--jb-good-soft); border-radius: 8px; padding: 12px 14px; margin: 0 0 14px; font-size: 14px; }
  .terms { font-size: 13.5px; margin: 4px 0 2px; }
`;

/** Where to go after signing in: ?next=/somewhere (same-site paths only). */
function nextUrl(route: ActivatedRoute, fallback: string): string {
  const next = route.snapshot.queryParamMap.get('next') || '';
  return next.startsWith('/') && !next.startsWith('//') ? next : fallback;
}

@Component({
  selector: 'app-login',
  standalone: true,
  imports: AUTH_UI,
  template: `
  <app-public-layout [narrow]="true"><mat-card>
    <h1>Log in</h1>
    <p class="sub">Welcome back to LOJOB.</p>
    @if (error()) { <p class="error">{{ error() }}</p> }
    <form (ngSubmit)="submit()">
      <mat-form-field><mat-label>Email</mat-label>
        <input matInput name="email" type="email" [(ngModel)]="email" required autocomplete="username"></mat-form-field>
      <mat-form-field><mat-label>Password</mat-label>
        <input matInput name="password" [type]="show() ? 'text' : 'password'" [(ngModel)]="password" required
               autocomplete="current-password">
        <button mat-icon-button matSuffix type="button" (click)="show.set(!show())" [attr.aria-label]="show() ? 'Hide password' : 'Show password'">
          <mat-icon>{{ show() ? 'visibility_off' : 'visibility' }}</mat-icon></button></mat-form-field>
      <div class="row"><span></span><a routerLink="/forgot-password">Forgot password?</a></div>
      <button mat-flat-button color="primary" class="submit" [disabled]="busy() || !email || !password">Log in</button>
    </form>
    <p class="switch">New to LOJOB? <a routerLink="/signup">Create an account</a></p>
  </mat-card></app-public-layout>`,
  styles: [CARD_STYLES],
})
export class LoginComponent {
  private auth = inject(AuthService);
  private router = inject(Router);
  private route = inject(ActivatedRoute);
  email = ''; password = '';
  busy = signal(false); show = signal(false); error = signal('');

  submit(): void {
    this.busy.set(true); this.error.set('');
    this.auth.login(this.email, this.password).subscribe({
      next: () => this.router.navigateByUrl(nextUrl(this.route, '/dashboard')),
      error: e => { this.error.set(errorText(e)); this.busy.set(false); },
    });
  }
}

@Component({
  selector: 'app-signup',
  standalone: true,
  imports: AUTH_UI,
  template: `
  <app-public-layout [narrow]="true"><mat-card>
    <h1>Create your account</h1>
    <p class="sub">Free. Takes a minute, then a short setup.</p>
    @if (error()) { <p class="error">{{ error() }}</p> }
    <form (ngSubmit)="submit()">
      <mat-form-field><mat-label>Full name</mat-label>
        <input matInput name="name" [(ngModel)]="fullName" required autocomplete="name"></mat-form-field>
      <mat-form-field><mat-label>Email</mat-label>
        <input matInput name="email" type="email" [(ngModel)]="email" required autocomplete="email"></mat-form-field>
      <mat-form-field><mat-label>Password</mat-label>
        <input matInput name="password" [type]="show() ? 'text' : 'password'" [(ngModel)]="password" required
               autocomplete="new-password">
        <button mat-icon-button matSuffix type="button" (click)="show.set(!show())" [attr.aria-label]="show() ? 'Hide password' : 'Show password'">
          <mat-icon>{{ show() ? 'visibility_off' : 'visibility' }}</mat-icon></button>
        <mat-hint>At least 8 characters, with a letter and a number</mat-hint></mat-form-field>
      <mat-checkbox class="terms" name="terms" [(ngModel)]="accept">
        I agree to the <a routerLink="/terms" target="_blank">Terms of Use</a> and
        <a routerLink="/privacy" target="_blank">Privacy Policy</a></mat-checkbox>
      <button mat-flat-button color="primary" class="submit"
              [disabled]="busy() || !accept || !fullName || !email || password.length < 8">Sign up</button>
    </form>
    <p class="switch">Already have an account? <a routerLink="/login">Log in</a></p>
  </mat-card></app-public-layout>`,
  styles: [CARD_STYLES],
})
export class SignupComponent {
  private auth = inject(AuthService);
  private router = inject(Router);
  private notify = inject(Notify);
  fullName = ''; email = ''; password = ''; accept = false;
  busy = signal(false); show = signal(false); error = signal('');

  submit(): void {
    this.busy.set(true); this.error.set('');
    this.auth.register(this.email, this.password, this.fullName, this.accept).subscribe({
      next: () => this.auth.login(this.email, this.password).subscribe({
        next: () => {
          this.notify.ok('Account created. Check your inbox to confirm your email.');
          this.router.navigateByUrl('/setup');
        },
        error: e => { this.error.set(errorText(e)); this.busy.set(false); },
      }),
      error: e => { this.error.set(errorText(e)); this.busy.set(false); },
    });
  }
}

@Component({
  selector: 'app-forgot-password',
  standalone: true,
  imports: AUTH_UI,
  template: `
  <app-public-layout [narrow]="true"><mat-card>
    <h1>Forgot your password?</h1>
    <p class="sub">Enter your email and we'll send you a link to choose a new one.</p>
    @if (sent()) {
      <p class="done">{{ sent() }}</p>
    } @else {
      @if (error()) { <p class="error">{{ error() }}</p> }
      <form (ngSubmit)="submit()">
        <mat-form-field><mat-label>Email</mat-label>
          <input matInput name="email" type="email" [(ngModel)]="email" required autocomplete="email"></mat-form-field>
        <button mat-flat-button color="primary" class="submit" [disabled]="busy() || !email">Send reset link</button>
      </form>
    }
    <p class="switch"><a routerLink="/login">Back to log in</a></p>
  </mat-card></app-public-layout>`,
  styles: [CARD_STYLES],
})
export class ForgotPasswordComponent {
  private api = inject(ApiService);
  email = '';
  busy = signal(false); sent = signal(''); error = signal('');

  submit(): void {
    this.busy.set(true); this.error.set('');
    this.api.post('/auth/forgot-password', { email: this.email }).subscribe({
      next: r => this.sent.set(r.message),
      error: e => { this.error.set(errorText(e)); this.busy.set(false); },
    });
  }
}

@Component({
  selector: 'app-reset-password',
  standalone: true,
  imports: AUTH_UI,
  template: `
  <app-public-layout [narrow]="true"><mat-card>
    <h1>Choose a new password</h1>
    @if (done()) {
      <p class="done">{{ done() }}</p>
      <a mat-flat-button color="primary" class="submit" routerLink="/login">Log in</a>
    } @else if (!token) {
      <p class="error">This link is incomplete. Ask for a new one.</p>
      <a mat-stroked-button routerLink="/forgot-password">Send a new link</a>
    } @else {
      <p class="sub">After this, you'll be signed out everywhere else.</p>
      @if (error()) { <p class="error">{{ error() }}</p> }
      <form (ngSubmit)="submit()">
        <mat-form-field><mat-label>New password</mat-label>
          <input matInput name="password" type="password" [(ngModel)]="password" required autocomplete="new-password">
          <mat-hint>At least 8 characters, with a letter and a number</mat-hint></mat-form-field>
        <button mat-flat-button color="primary" class="submit" [disabled]="busy() || password.length < 8">Save password</button>
      </form>
    }
  </mat-card></app-public-layout>`,
  styles: [CARD_STYLES],
})
export class ResetPasswordComponent {
  private api = inject(ApiService);
  token = inject(ActivatedRoute).snapshot.queryParamMap.get('token') || '';
  password = '';
  busy = signal(false); done = signal(''); error = signal('');

  submit(): void {
    this.busy.set(true); this.error.set('');
    this.api.post('/auth/reset-password', { token: this.token, new_password: this.password }).subscribe({
      next: r => this.done.set(r.message),
      error: e => { this.error.set(errorText(e)); this.busy.set(false); },
    });
  }
}

@Component({
  selector: 'app-verify-email',
  standalone: true,
  imports: AUTH_UI,
  template: `
  <app-public-layout [narrow]="true"><mat-card>
    <h1>Confirm your email</h1>
    @if (state() === 'working') { <p class="sub">Checking your link…</p> }
    @if (state() === 'ok') {
      <p class="done">Thanks! Your email is confirmed.</p>
      <a mat-flat-button color="primary" class="submit" routerLink="/dashboard">Go to your dashboard</a>
    }
    @if (state() === 'error') {
      <p class="error">{{ error() }}</p>
      <p class="sub">Log in and use "Resend confirmation email" on your Account page.</p>
      <a mat-stroked-button routerLink="/login">Log in</a>
    }
  </mat-card></app-public-layout>`,
  styles: [CARD_STYLES],
})
export class VerifyEmailComponent implements OnInit {
  private api = inject(ApiService);
  private token = inject(ActivatedRoute).snapshot.queryParamMap.get('token') || '';
  state = signal<'working' | 'ok' | 'error'>('working');
  error = signal('');

  ngOnInit(): void {
    if (!this.token) { this.error.set('This link is incomplete.'); this.state.set('error'); return; }
    this.api.post('/auth/verify-email', { token: this.token }).subscribe({
      next: () => this.state.set('ok'),
      error: e => { this.error.set(errorText(e)); this.state.set('error'); },
    });
  }
}
