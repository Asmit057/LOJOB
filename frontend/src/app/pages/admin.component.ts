import { Component, inject, OnInit, signal } from '@angular/core';
import { ApiService } from '../core/api.service';
import { AuthService } from '../core/auth';
import { Notify, pretty, UI } from '../core/ui';

interface AdminUserRow {
  id: string; email: string; is_active: boolean; email_verified: boolean; created_at: string;
  last_login_at: string | null; jobs_found: number; applied: number;
}

/** Admin: site numbers, users, job sources and recent errors. Only for ADMIN_EMAILS accounts. */
@Component({
  selector: 'app-admin',
  standalone: true,
  imports: UI,
  template: `
  @if (!auth.me()?.is_admin) {
    <mat-card class="pad"><p>This page is only for admins.</p></mat-card>
  } @else {
    @if (overview(); as o) {
      <div class="stats">
        <div class="stat"><div class="value">{{ o.users.total }}</div><div class="label">Users ({{ o.users.new_7d }} new this week)</div></div>
        <div class="stat"><div class="value">{{ o.users.active_7d }}</div><div class="label">Active this week</div></div>
        <div class="stat"><div class="value">{{ o.searches.jobs_found_24h }}</div><div class="label">Jobs found (24h)</div></div>
        <div class="stat"><div class="value">{{ o.applications.submitted_24h }}</div><div class="label">Applied (24h) · {{ o.applications.submitted_total }} total</div></div>
        <div class="stat"><div class="value" [class.bad-text]="o.searches.failed_24h">{{ o.searches.failed_24h }}/{{ o.searches.runs_24h }}</div><div class="label">Failed searches (24h)</div></div>
      </div>
    }

    <mat-tab-group animationDuration="0">
      <mat-tab label="Users">
        <div class="pad">
          <mat-form-field class="search"><mat-label>Search by email</mat-label>
            <input matInput [(ngModel)]="q" (keyup.enter)="loadUsers()"><mat-icon matSuffix>search</mat-icon></mat-form-field>
          <table mat-table [dataSource]="users()" class="table">
            <ng-container matColumnDef="email"><th mat-header-cell *matHeaderCellDef>Email</th>
              <td mat-cell *matCellDef="let u">{{ u.email }} @if (!u.email_verified) { <span class="pill muted">unconfirmed</span> }</td></ng-container>
            <ng-container matColumnDef="joined"><th mat-header-cell *matHeaderCellDef>Joined</th>
              <td mat-cell *matCellDef="let u">{{ u.created_at | date: 'd MMM y' }}</td></ng-container>
            <ng-container matColumnDef="last"><th mat-header-cell *matHeaderCellDef>Last login</th>
              <td mat-cell *matCellDef="let u">{{ (u.last_login_at | date: 'd MMM, HH:mm') || '—' }}</td></ng-container>
            <ng-container matColumnDef="jobs"><th mat-header-cell *matHeaderCellDef>Jobs</th>
              <td mat-cell *matCellDef="let u">{{ u.jobs_found }}</td></ng-container>
            <ng-container matColumnDef="applied"><th mat-header-cell *matHeaderCellDef>Applied</th>
              <td mat-cell *matCellDef="let u">{{ u.applied }}</td></ng-container>
            <ng-container matColumnDef="active"><th mat-header-cell *matHeaderCellDef>Active</th>
              <td mat-cell *matCellDef="let u"><mat-slide-toggle [checked]="u.is_active" [disabled]="u.id === auth.me()?.id"
                (change)="setActive(u, $event.checked)"></mat-slide-toggle></td></ng-container>
            <tr mat-header-row *matHeaderRowDef="cols"></tr>
            <tr mat-row *matRowDef="let row; columns: cols"></tr>
          </table>
        </div>
      </mat-tab>

      <mat-tab label="Job sources">
        <div class="pad">
          <table mat-table [dataSource]="overview()?.sources || []" class="table">
            <ng-container matColumnDef="name"><th mat-header-cell *matHeaderCellDef>Source</th>
              <td mat-cell *matCellDef="let s">{{ s.name }}</td></ng-container>
            <ng-container matColumnDef="status"><th mat-header-cell *matHeaderCellDef>Status</th>
              <td mat-cell *matCellDef="let s"><span class="pill" [class.good]="s.status === 'HEALTHY'"
                [class.warn]="s.status === 'DEGRADED'" [class.bad]="s.status === 'FAILING'">{{ pretty(s.status) }}</span></td></ng-container>
            <ng-container matColumnDef="ok"><th mat-header-cell *matHeaderCellDef>Last success</th>
              <td mat-cell *matCellDef="let s">{{ (s.last_success_at | date: 'd MMM, HH:mm') || '—' }}</td></ng-container>
            <ng-container matColumnDef="error"><th mat-header-cell *matHeaderCellDef>Last error</th>
              <td mat-cell *matCellDef="let s" class="err">{{ s.last_error || '' }}</td></ng-container>
            <tr mat-header-row *matHeaderRowDef="sourceCols"></tr>
            <tr mat-row *matRowDef="let row; columns: sourceCols"></tr>
          </table>
        </div>
      </mat-tab>

      <mat-tab label="Errors">
        <div class="pad">
          @if (errors(); as e) {
            <h3>Failed applications</h3>
            @for (a of e.applications; track $index) {
              <div class="err-row"><span class="when">{{ a.when | date: 'd MMM, HH:mm' }}</span>
                <b>{{ a.title }}</b> · {{ a.company }} <span class="muted">({{ a.user }})</span>
                <div class="err">{{ a.error || pretty(a.status) }}</div></div>
            } @empty { <p class="muted">None.</p> }
            <h3>Failed job searches</h3>
            @for (r of e.searches; track $index) {
              <div class="err-row"><span class="when">{{ r.when | date: 'd MMM, HH:mm' }}</span>
                <span class="muted">{{ r.user }}</span><div class="err">{{ r.error || pretty(r.status) }}</div></div>
            } @empty { <p class="muted">None.</p> }
            <h3>Failed background tasks</h3>
            @for (t of e.background_tasks; track $index) {
              <div class="err-row"><span class="when">{{ t.when | date: 'd MMM, HH:mm' }}</span>
                <b>{{ pretty(t.task) }}</b> <span class="muted">({{ t.user }})</span><div class="err">{{ t.error }}</div></div>
            } @empty { <p class="muted">None.</p> }
          }
        </div>
      </mat-tab>
    </mat-tab-group>
  }`,
  styles: [`
    .pad { padding: 16px 4px; }
    .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 14px; margin-bottom: 18px; }
    .stat { background: #fff; border: 1px solid var(--jb-border); border-radius: 12px; padding: 14px 16px; }
    .stat .value { font-size: 24px; font-weight: 700; }
    .search { width: 320px; max-width: 100%; }
    .table { width: 100%; background: #fff; border: 1px solid var(--jb-border); border-radius: 12px; overflow: hidden; }
    .err { color: var(--jb-bad); font-size: 13px; word-break: break-word; }
    .err-row { background: #fff; border: 1px solid var(--jb-border); border-radius: 10px; padding: 10px 14px; margin-bottom: 8px; }
    .when { color: var(--jb-muted); font-size: 12.5px; margin-right: 8px; }
    h3 { margin: 18px 0 8px; font-size: 15px; }
  `],
})
export class AdminComponent implements OnInit {
  auth = inject(AuthService);
  private api = inject(ApiService);
  private notify = inject(Notify);
  pretty = pretty;
  overview = signal<any>(null);
  errors = signal<any>(null);
  users = signal<AdminUserRow[]>([]);
  q = '';
  cols = ['email', 'joined', 'last', 'jobs', 'applied', 'active'];
  sourceCols = ['name', 'status', 'ok', 'error'];

  ngOnInit(): void {
    this.api.get('/admin/overview').subscribe(o => this.overview.set(o));
    this.api.get('/admin/errors').subscribe(e => this.errors.set(e));
    this.loadUsers();
  }

  loadUsers(): void { this.api.get<AdminUserRow[]>('/admin/users', { q: this.q }).subscribe(u => this.users.set(u)); }

  setActive(u: AdminUserRow, active: boolean): void {
    this.api.patch(`/admin/users/${u.id}`, { is_active: active }).subscribe({
      next: () => { u.is_active = active; this.notify.ok(active ? 'Account activated' : 'Account deactivated'); },
      error: e => { this.notify.err(e); this.loadUsers(); },
    });
  }
}
