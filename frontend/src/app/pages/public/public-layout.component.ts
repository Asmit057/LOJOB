import { Component, inject, input } from '@angular/core';
import { RouterLink } from '@angular/router';
import { MatButtonModule } from '@angular/material/button';
import { MatIconModule } from '@angular/material/icon';
import { AuthService } from '../../core/auth';

/** Shared frame for public pages: a slim header, the page content, and a footer with the legal links. */
@Component({
  selector: 'app-public-layout',
  standalone: true,
  imports: [RouterLink, MatButtonModule, MatIconModule],
  template: `
  <header class="top">
    <a class="brand" routerLink="/"><span class="logo"><mat-icon>bolt</mat-icon></span>LOJOB</a>
    <span class="spacer"></span>
    @if (auth.loggedIn()) {
      <a mat-flat-button color="primary" routerLink="/dashboard">Open dashboard</a>
    } @else {
      <a mat-button routerLink="/login">Log in</a>
      <a mat-flat-button color="primary" routerLink="/signup">Sign up free</a>
    }
  </header>
  <main [class.narrow]="narrow()"><ng-content /></main>
  <footer>
    <span>© {{ year }} LOJOB</span>
    <a routerLink="/privacy">Privacy</a>
    <a routerLink="/terms">Terms</a>
  </footer>`,
  styles: [`
    :host { display: flex; flex-direction: column; min-height: 100vh; background: var(--jb-bg); }
    .top { display: flex; align-items: center; gap: 8px; padding: 14px 28px; background: #fff; border-bottom: 1px solid var(--jb-border); }
    .brand { display: flex; align-items: center; gap: 10px; font-weight: 800; letter-spacing: .08em; font-size: 18px;
      color: var(--jb-text); text-decoration: none; }
    .logo { width: 34px; height: 34px; border-radius: 10px; display: grid; place-items: center; color: #fff;
      background: linear-gradient(135deg, var(--mat-sys-primary), #7c4dff); }
    .spacer { flex: 1; }
    main { flex: 1; width: 100%; max-width: 1100px; margin: 0 auto; padding: 40px 24px; box-sizing: border-box; }
    main.narrow { max-width: 460px; display: flex; flex-direction: column; justify-content: center; }
    footer { display: flex; gap: 20px; justify-content: center; padding: 22px; color: var(--jb-muted); font-size: 13px;
      border-top: 1px solid var(--jb-border); }
    footer a { color: var(--jb-muted); }
    @media (max-width: 600px) { .top { padding: 12px 14px; } main { padding: 28px 16px; } }
  `],
})
export class PublicLayoutComponent {
  auth = inject(AuthService);
  narrow = input(false);
  year = new Date().getFullYear();
}
