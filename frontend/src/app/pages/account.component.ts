import { Component, inject, OnInit, signal } from '@angular/core';
import { ApiService } from '../core/api.service';
import { AuthService, Tokens } from '../core/auth';
import { Notify, UI } from '../core/ui';

/** Account: email confirmation, password, download your data, delete your account. */
@Component({
  selector: 'app-account',
  standalone: true,
  imports: UI,
  template: `
  @if (auth.me(); as me) {
    <mat-card class="block">
      <h2>Your account</h2>
      <div class="line"><mat-icon>mail</mat-icon><b>{{ me.email }}</b>
        @if (me.email_verified) { <span class="pill good">Confirmed</span> }
        @else { <span class="pill warn">Not confirmed</span>
          <button mat-stroked-button (click)="resend()" [disabled]="busy()">Resend confirmation email</button> }
      </div>
      <p class="muted small">Member since {{ me.created_at | date: 'd MMM y' }}</p>
    </mat-card>

    <mat-card class="block">
      <h2>Change password</h2>
      <p class="muted">You'll stay signed in here. Other devices will be signed out.</p>
      <form class="form" (ngSubmit)="changePassword()">
        <mat-form-field><mat-label>Current password</mat-label>
          <input matInput type="password" name="cur" [(ngModel)]="current" autocomplete="current-password" required></mat-form-field>
        <mat-form-field><mat-label>New password</mat-label>
          <input matInput type="password" name="new" [(ngModel)]="next" autocomplete="new-password" required>
          <mat-hint>At least 8 characters, with a letter and a number</mat-hint></mat-form-field>
        <div><button mat-flat-button color="primary" [disabled]="busy() || !current || next.length < 8">Change password</button></div>
      </form>
    </mat-card>

    <mat-card class="block">
      <h2>Download your data</h2>
      <p class="muted">A ZIP file with your profile, preferences, jobs, applications and resume files.</p>
      <button mat-stroked-button (click)="download()"><mat-icon>download</mat-icon> Download my data</button>
    </mat-card>

    <mat-card class="block danger">
      <h2>Delete account</h2>
      <p>This deletes your account, resumes, jobs and applications <b>for good</b>. It can't be undone.</p>
      @if (!deleting()) {
        <button mat-stroked-button color="warn" (click)="deleting.set(true)">Delete my account…</button>
      } @else {
        <form class="form" (ngSubmit)="deleteAccount()">
          <mat-form-field><mat-label>Your password</mat-label>
            <input matInput type="password" name="pw" [(ngModel)]="deletePassword" autocomplete="current-password"></mat-form-field>
          <mat-form-field><mat-label>Type DELETE to confirm</mat-label>
            <input matInput name="confirm" [(ngModel)]="confirm" autocomplete="off"></mat-form-field>
          <div class="actions">
            <button mat-flat-button color="warn" [disabled]="busy() || confirm !== 'DELETE' || !deletePassword">Delete forever</button>
            <button mat-button type="button" (click)="deleting.set(false)">Cancel</button>
          </div>
        </form>
      }
    </mat-card>
  }`,
  styles: [`
    .block { padding: 22px 24px; margin-bottom: 18px; max-width: 720px; }
    h2 { margin: 0 0 8px; font-size: 18px; }
    .line { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
    .line mat-icon { color: var(--jb-muted); }
    .form { display: flex; flex-direction: column; gap: 4px; max-width: 420px; margin-top: 8px; }
    .actions { display: flex; gap: 8px; }
    .danger { border-color: #fecdca; }
  `],
})
export class AccountComponent implements OnInit {
  auth = inject(AuthService);
  private api = inject(ApiService);
  private notify = inject(Notify);
  busy = signal(false); deleting = signal(false);
  current = ''; next = ''; deletePassword = ''; confirm = '';

  ngOnInit(): void { this.auth.loadMe(); }

  resend(): void {
    this.busy.set(true);
    this.api.post('/auth/resend-verification').subscribe({
      next: r => { r.ok ? this.notify.ok(r.message) : this.notify.err({ message: r.message }); this.busy.set(false); },
      error: e => { this.notify.err(e); this.busy.set(false); },
    });
  }

  changePassword(): void {
    this.busy.set(true);
    this.api.post<Tokens>('/users/me/change-password', { current_password: this.current, new_password: this.next })
      .subscribe({
        next: t => { this.auth.store(t); this.current = this.next = ''; this.busy.set(false); this.notify.ok('Password changed'); },
        error: e => { this.notify.err(e); this.busy.set(false); },
      });
  }

  download(): void { this.api.download('/users/me/export', 'lojob-my-data.zip'); }

  deleteAccount(): void {
    this.busy.set(true);
    this.api.delete('/users/me', { password: this.deletePassword, confirm: this.confirm }).subscribe({
      next: () => { this.notify.ok('Your account was deleted'); this.auth.logout(); },
      error: e => { this.notify.err(e); this.busy.set(false); },
    });
  }
}
