import { BreakpointObserver } from '@angular/cdk/layout';
import { Component, inject, OnDestroy, OnInit, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { NavigationEnd, Router, RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { MatBadgeModule } from '@angular/material/badge';
import { MatButtonModule } from '@angular/material/button';
import { MatIconModule } from '@angular/material/icon';
import { MatSidenavModule } from '@angular/material/sidenav';
import { MatToolbarModule } from '@angular/material/toolbar';
import { MatTooltipModule } from '@angular/material/tooltip';
import { filter } from 'rxjs';
import { ApiService } from './core/api.service';
import { AuthService } from './core/auth';

interface NavItem { path: string; icon: string; label: string; }

@Component({
  selector: 'app-shell',
  standalone: true,
  imports: [RouterOutlet, RouterLink, RouterLinkActive, MatSidenavModule, MatToolbarModule, MatIconModule,
    MatButtonModule, MatBadgeModule, MatTooltipModule],
  template: `
  <mat-sidenav-container class="shell">
    <mat-sidenav #drawer [mode]="small() ? 'over' : 'side'" [opened]="!small()" class="nav">
      <a class="brand" routerLink="/dashboard">
        <span class="logo"><mat-icon>bolt</mat-icon></span>
        <span><span class="name">LOJOB</span><span class="tag">Auto-apply copilot</span></span>
      </a>
      <nav>
        @for (g of groups; track g.title) {
          <div class="group-title">{{ g.title }}</div>
          @for (item of g.items; track item.path) {
            @if (item.path !== '/admin' || auth.me()?.is_admin) {
            <a class="nav-item" [routerLink]="item.path" routerLinkActive="active" (click)="small() && drawer.close()">
              <mat-icon>{{ item.icon }}</mat-icon><span>{{ item.label }}</span>
              @if (item.path === '/notifications' && unread()) { <span class="count">{{ unread() }}</span> }
            </a>
            }
          }
        }
      </nav>
    </mat-sidenav>

    <mat-sidenav-content class="main">
      <mat-toolbar class="top">
        @if (small()) { <button mat-icon-button (click)="drawer.toggle()" aria-label="Menu"><mat-icon>menu</mat-icon></button> }
        <span class="title">{{ title() }}</span>
        <span class="spacer"></span>
        <a mat-icon-button routerLink="/notifications" aria-label="Notifications" matTooltip="Notifications">
          <mat-icon [matBadge]="unread() || null" matBadgeColor="warn" matBadgeSize="small">notifications</mat-icon>
        </a>
        <button mat-stroked-button class="signout" (click)="auth.logout()"><mat-icon>logout</mat-icon> Sign out</button>
      </mat-toolbar>
      @if (auth.me(); as me) {
        @if (!me.email_verified) {
          <div class="verify">Please confirm your email address, <b>{{ me.email }}</b>, using the link we email you.
            <a routerLink="/account">Send a new link</a></div>
        }
      }
      <main class="content"><router-outlet /></main>
    </mat-sidenav-content>
  </mat-sidenav-container>`,
  styles: [`
    .shell { height: 100vh; }
    .nav { width: 248px; border-right: 1px solid var(--jb-border) !important; padding: 0 12px 16px; }
    .brand { display: flex; align-items: center; gap: 12px; padding: 20px 8px 18px; text-decoration: none !important; color: var(--jb-text); }
    .logo { width: 38px; height: 38px; border-radius: 11px; display: grid; place-items: center; color: #fff;
      background: linear-gradient(135deg, var(--mat-sys-primary), #7c4dff); box-shadow: 0 4px 12px rgba(80, 70, 230, .25); }
    .name { display: block; font-weight: 800; font-size: 17px; letter-spacing: .08em; }
    .tag { display: block; font-size: 11.5px; color: var(--jb-muted); margin-top: 1px; }
    .group-title { font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: .08em; color: #98a2b3; padding: 16px 12px 6px; }
    .nav-item { display: flex; align-items: center; gap: 12px; height: 40px; padding: 0 12px; margin: 2px 0; border-radius: 10px;
      color: #344054; font-weight: 500; text-decoration: none !important; transition: background .15s, color .15s; }
    .nav-item mat-icon { font-size: 20px; width: 20px; height: 20px; color: #667085; }
    .nav-item:hover { background: #f2f4f8; }
    .nav-item.active { background: var(--jb-primary-soft); color: var(--jb-primary); }
    .nav-item.active mat-icon { color: var(--jb-primary); }
    .count { margin-left: auto; min-width: 22px; height: 20px; padding: 0 6px; border-radius: 999px; background: var(--jb-bad);
      color: #fff; font-size: 11px; font-weight: 700; display: grid; place-items: center; }
    .main { background: var(--jb-bg); }
    .top { position: sticky; top: 0; z-index: 3; border-bottom: 1px solid var(--jb-border); backdrop-filter: blur(8px); gap: 8px; padding: 0 24px; }
    .title { font-size: 16px; font-weight: 600; }
    .spacer { flex: 1; }
    .signout { margin-left: 4px; }
    .verify { background: var(--jb-warn-soft); color: var(--jb-warn); padding: 10px 32px; font-size: 13.5px;
      border-bottom: 1px solid #fedf89; }
    .content { padding: 28px 32px 40px; max-width: 1240px; margin: 0 auto; }
    @media (max-width: 900px) { .content { padding: 20px 16px 32px; } .top { padding: 0 8px; } }
  `],
})
export class ShellComponent implements OnInit, OnDestroy {
  auth = inject(AuthService);
  private api = inject(ApiService);
  private router = inject(Router);
  unread = signal(0);
  small = signal(false);
  title = signal('');
  private timer?: ReturnType<typeof setInterval>;

  groups: { title: string; items: NavItem[] }[] = [
    { title: 'Overview', items: [
      { path: '/setup', icon: 'rocket_launch', label: 'Setup wizard' },
      { path: '/dashboard', icon: 'space_dashboard', label: 'Dashboard' },
      { path: '/jobs', icon: 'work_outline', label: 'Jobs' },
      { path: '/applications', icon: 'send', label: 'Applications' },
    ] },
    { title: 'Your profile', items: [
      { path: '/profile', icon: 'person_outline', label: 'Profile' },
      { path: '/resumes', icon: 'description', label: 'Resumes' },
      { path: '/answers', icon: 'quiz', label: 'Answer Bank' },
      { path: '/preferences', icon: 'tune', label: 'Job Preferences' },
    ] },
    { title: 'Automation', items: [
      { path: '/settings', icon: 'settings_suggest', label: 'Auto-Apply Settings' },
      { path: '/integrations', icon: 'hub', label: 'Integrations' },
    ] },
    { title: 'Activity', items: [
      { path: '/notifications', icon: 'notifications_none', label: 'Notifications' },
      { path: '/history', icon: 'history', label: 'History' },
    ] },
    { title: 'Account', items: [
      { path: '/account', icon: 'manage_accounts', label: 'Account' },
      { path: '/admin', icon: 'admin_panel_settings', label: 'Admin' },
    ] },
  ];

  constructor() {
    inject(BreakpointObserver).observe('(max-width: 900px)').pipe(takeUntilDestroyed())
      .subscribe(r => this.small.set(r.matches));
    this.router.events.pipe(filter(e => e instanceof NavigationEnd), takeUntilDestroyed())
      .subscribe(() => this.updateTitle());
  }

  ngOnInit(): void {
    this.updateTitle();
    this.auth.loadMe();
    this.refresh();
    this.timer = setInterval(() => this.refresh(), 60000);
  }
  ngOnDestroy(): void { clearInterval(this.timer); }
  refresh(): void { this.api.get('/notifications/unread-count').subscribe(r => this.unread.set(r.unread)); }

  private updateTitle(): void {
    const url = this.router.url.split('?')[0];
    const item = this.groups.flatMap(g => g.items).find(i => url === i.path || url.startsWith(i.path + '/'));
    this.title.set(url.startsWith('/jobs/') ? 'Job details' : url === '/setup' ? 'Set up LOJOB' : item?.label ?? '');
  }
}
