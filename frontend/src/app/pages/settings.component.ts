import { Component, inject, OnInit, signal } from '@angular/core';
import { ApiService } from '../core/api.service';
import { csv, fromCsv, Notify, pretty, STATUS_COLORS, UI } from '../core/ui';

@Component({
  selector: 'app-settings',
  standalone: true,
  imports: [UI],
  template: `
  <div class="page-head"><div><h1>Auto-apply settings</h1><p class="page-sub">Control how, when and how often LOJOB applies for you.</p></div>
    @if (s(); as v) {
      <div class="actions">
        @if (v.automation_paused) { <button mat-flat-button color="primary" (click)="pause(false)"><mat-icon>play_arrow</mat-icon> Resume automation</button> }
        @else { <button mat-stroked-button (click)="pause(true)"><mat-icon>pause</mat-icon> Pause automation</button> }
        <button mat-button (click)="reset()">Reset to defaults</button>
      </div>
    }
  </div>
  @if (s(); as v) {
    <div class="grid2">
      <mat-card><mat-card-header><mat-card-title>Submission</mat-card-title></mat-card-header><mat-card-content class="stack">
        <mat-slide-toggle [(ngModel)]="v.dry_run_mode" name="dry">Dry-run mode: fill forms and take screenshots, never submit</mat-slide-toggle>
        <mat-slide-toggle [(ngModel)]="v.auto_apply_enabled" name="aae">Allow automatic submission</mat-slide-toggle>
        <mat-form-field appearance="outline"><mat-label>Approval mode</mat-label>
          <mat-select [(ngModel)]="v.approval_mode" name="am">
            <mat-option value="AUTO">Fully automatic</mat-option><mat-option value="SEMI_AUTO">Semi-automatic (approve each one)</mat-option>
            <mat-option value="HYBRID">Hybrid (rules decide)</mat-option></mat-select></mat-form-field>
        <mat-form-field appearance="outline"><mat-label>Resume</mat-label>
          <mat-select [(ngModel)]="v.resume_mode" name="rm">
            <mat-option value="JOB_SPECIFIC_RESUME">Tailored per job (from verified facts)</mat-option>
            <mat-option value="SAME_RESUME">My original resume, unchanged</mat-option></mat-select></mat-form-field>
        <mat-slide-toggle [(ngModel)]="v.cover_letter_enabled" name="cl">Write a cover letter for every job</mat-slide-toggle>
        <mat-slide-toggle [(ngModel)]="v.smart_answers_enabled" name="sa">Answer open questions with AI (from your verified profile only)</mat-slide-toggle>
        <mat-slide-toggle [(ngModel)]="v.require_approval_low_confidence" name="lc">Ask me when a score is low-confidence</mat-slide-toggle>
        <mat-slide-toggle [(ngModel)]="v.duplicate_prevention" name="dp">Duplicate prevention</mat-slide-toggle>
        <mat-form-field appearance="outline"><mat-label>Duplicate window (days)</mat-label><input matInput type="number" [(ngModel)]="v.duplicate_window_days" name="dw"></mat-form-field>
      </mat-card-content></mat-card>

      <mat-card><mat-card-header><mat-card-title>Filtering &amp; limits</mat-card-title></mat-card-header><mat-card-content class="stack">
        <mat-slide-toggle [(ngModel)]="v.job_filtering_enabled" name="jf">Only queue jobs at or above the minimum score</mat-slide-toggle>
        <mat-form-field appearance="outline"><mat-label>Minimum match score (%)</mat-label><input matInput type="number" min="0" max="100" [(ngModel)]="v.minimum_match_score" name="mms"></mat-form-field>
        <mat-slide-toggle [(ngModel)]="v.daily_limit_enabled" name="dle">Daily limit</mat-slide-toggle>
        <mat-form-field appearance="outline"><mat-label>Applications per day</mat-label><input matInput type="number" [(ngModel)]="v.daily_application_limit" name="dal"></mat-form-field>
        <mat-form-field appearance="outline"><mat-label>Per company per day (blank = no cap)</mat-label><input matInput type="number" [(ngModel)]="v.per_company_daily_limit" name="pcl"></mat-form-field>
        <mat-form-field appearance="outline"><mat-label>Search every (minutes)</mat-label><input matInput type="number" [(ngModel)]="v.search_interval_minutes" name="si"></mat-form-field>
        <mat-form-field appearance="outline"><mat-label>Timezone</mat-label><input matInput [(ngModel)]="v.timezone" name="tz"></mat-form-field>
      </mat-card-content></mat-card>

      @if (v.approval_mode === 'HYBRID') {
        <mat-card><mat-card-header><mat-card-title>Hybrid rules</mat-card-title>
          <mat-card-subtitle>Submitted automatically only if every rule passes; otherwise it waits for you</mat-card-subtitle></mat-card-header>
          <mat-card-content class="stack">
            <mat-form-field appearance="outline"><mat-label>Auto-apply at score ≥</mat-label><input matInput type="number" [(ngModel)]="v.hybrid_auto_apply_min_score" name="hs"></mat-form-field>
            <mat-form-field appearance="outline"><mat-label>Minimum confidence</mat-label>
              <mat-select [(ngModel)]="v.hybrid_rules.min_confidence" name="mc">@for (c of ['LOW','MEDIUM','HIGH']; track c) { <mat-option [value]="c">{{ pretty(c) }}</mat-option> }</mat-select></mat-form-field>
            <mat-form-field appearance="outline"><mat-label>Always ask for these channels</mat-label>
              <mat-select multiple [(ngModel)]="v.hybrid_rules.approval_channels" name="ac"><mat-option value="ATS_FORM">ATS forms</mat-option><mat-option value="EMAIL">Email applications</mat-option></mat-select></mat-form-field>
            <mat-form-field appearance="outline"><mat-label>Always ask for these companies</mat-label><input matInput [(ngModel)]="companies" name="aco"></mat-form-field>
            <mat-slide-toggle [(ngModel)]="v.hybrid_rules.approval_if_missing_required_skills" name="ms">Ask when required skills are missing</mat-slide-toggle>
            <mat-slide-toggle [(ngModel)]="v.hybrid_rules.approval_if_remote_abroad" name="ra">Ask for remote roles limited to another country</mat-slide-toggle>
          </mat-card-content></mat-card>
      }

      <mat-card><mat-card-header><mat-card-title>Match weights</mat-card-title><mat-card-subtitle class="sub-gap">Must add up to 100 (now {{ weightSum() }})</mat-card-subtitle></mat-card-header>
        <mat-card-content class="form-grid">
          @for (k of weightKeys; track k) {
            <mat-form-field appearance="outline"><mat-label>{{ pretty(k) }}</mat-label><input matInput type="number" [(ngModel)]="v.match_weights[k]" [name]="'w' + k"></mat-form-field> }
        </mat-card-content></mat-card>

      <mat-card><mat-card-header><mat-card-title>Notifications</mat-card-title></mat-card-header><mat-card-content class="stack">
        <mat-slide-toggle [(ngModel)]="v.notification_settings.email_enabled" name="ne">Email me notifications</mat-slide-toggle>
        <mat-form-field appearance="outline"><mat-label>Email these</mat-label>
          <mat-select multiple [(ngModel)]="v.notification_settings.email_types" name="nt">@for (t of noteTypes; track t) { <mat-option [value]="t">{{ pretty(t) }}</mat-option> }</mat-select></mat-form-field>
        <mat-form-field appearance="outline"><mat-label>High-match alert at ≥</mat-label><input matInput type="number" [(ngModel)]="v.notification_settings.high_match_threshold" name="hm"></mat-form-field>
        <mat-slide-toggle [(ngModel)]="v.notification_settings.daily_summary_enabled" name="ds">Daily summary</mat-slide-toggle>
        <mat-slide-toggle [(ngModel)]="v.notification_settings.inbox_tracking_enabled" name="it">Suggest status updates from company replies</mat-slide-toggle>
        <mat-form-field appearance="outline"><mat-label>Send these on WhatsApp</mat-label>
          <mat-select multiple [(ngModel)]="v.notification_settings.whatsapp_types" name="wt">@for (t of noteTypes; track t) { <mat-option [value]="t">{{ pretty(t) }}</mat-option> }</mat-select>
          <mat-hint>Connect WhatsApp on the <a routerLink="/integrations">Integrations</a> page first</mat-hint></mat-form-field>
        <button mat-button (click)="testEmail()">Send me a test email</button>
      </mat-card-content></mat-card>

      <mat-card><mat-card-header><mat-card-title>Job alerts</mat-card-title>
        <mat-card-subtitle>Jobs LOJOB can't apply to for you (LinkedIn, Naukri, Workday, CAPTCHA…) are sent to you with a cover letter</mat-card-subtitle></mat-card-header>
        <mat-card-content class="stack">
          <mat-slide-toggle [(ngModel)]="v.notification_settings.job_alerts_enabled" name="ja">Send me job alerts</mat-slide-toggle>
          <mat-form-field appearance="outline"><mat-label>Send to</mat-label>
            <mat-select multiple [(ngModel)]="v.notification_settings.job_alert_channels" name="jc">
              <mat-option value="EMAIL">Email</mat-option><mat-option value="WHATSAPP">WhatsApp</mat-option></mat-select></mat-form-field>
          <mat-form-field appearance="outline"><mat-label>Only jobs scoring at least (%)</mat-label>
            <input matInput type="number" min="0" max="100" [(ngModel)]="v.notification_settings.job_alert_min_score" name="jm"></mat-form-field>
          <mat-form-field appearance="outline"><mat-label>Jobs per alert (max 30)</mat-label>
            <input matInput type="number" min="1" max="30" [(ngModel)]="v.notification_settings.job_alert_max_jobs" name="jx"></mat-form-field>
          <div><button mat-stroked-button (click)="sendAlert()" [disabled]="sending()"><mat-icon>send</mat-icon> Send an alert now</button></div>
        </mat-card-content></mat-card>
    </div>
    <div class="sticky-save"><button mat-flat-button color="primary" (click)="save()">Save settings</button></div>
  }

  <h2>What auto-apply would do now</h2>
  @if (preview(); as p) {
    <p class="muted">Today: {{ p.summary.auto_apply_today }} automatic, {{ p.summary.auto_apply_later }} later (limits),
      {{ p.summary.needs_approval }} need approval, {{ p.summary.user_assisted }} assisted, {{ p.summary.blocked }} blocked. {{ p.note }}</p>
    <table mat-table [dataSource]="p.items" class="full">
      <ng-container matColumnDef="score"><th mat-header-cell *matHeaderCellDef>Score</th><td mat-cell *matCellDef="let i">{{ i.match_score }}</td></ng-container>
      <ng-container matColumnDef="job"><th mat-header-cell *matHeaderCellDef>Job</th><td mat-cell *matCellDef="let i"><b>{{ i.title }}</b><div class="small">{{ i.company_name }}</div></td></ng-container>
      <ng-container matColumnDef="out"><th mat-header-cell *matHeaderCellDef>Outcome</th><td mat-cell *matCellDef="let i">
        <span class="pill {{ colors[i.outcome] }}">{{ pretty(i.outcome) }}</span> <span class="small">{{ i.when }}</span></td></ng-container>
      <ng-container matColumnDef="why"><th mat-header-cell *matHeaderCellDef>Why</th><td mat-cell *matCellDef="let i" class="small">{{ i.reasons.join('; ') }}</td></ng-container>
      <tr mat-header-row *matHeaderRowDef="cols"></tr><tr mat-row *matRowDef="let row; columns: cols"></tr>
    </table>
  }`,
  styles: [`.stack { display: flex; flex-direction: column; gap: 10px; padding-top: 8px; } .sub-gap { margin-bottom: 12px; }
    .sticky-save { position: sticky; bottom: 0; background: #fff; padding: 12px 0; border-top: 1px solid #e4e7eb; }`],
})
export class SettingsComponent implements OnInit {
  private api = inject(ApiService);
  private notify = inject(Notify);
  pretty = pretty;
  colors = STATUS_COLORS;
  s = signal<any>(null);
  preview = signal<any>(null);
  sending = signal(false);
  companies = '';
  weightKeys = ['skills', 'experience', 'semantic', 'location', 'employment_type', 'salary'];
  noteTypes = ['DAILY_SUMMARY', 'HIGH_MATCH', 'APPLICATION_SUBMITTED', 'APPLICATION_FAILED', 'ACTION_REQUIRED', 'INTERVIEW', 'STATUS_UPDATE'];
  cols = ['score', 'job', 'out', 'why'];

  ngOnInit(): void { this.load(); }
  load(): void {
    this.api.get('/settings').subscribe(v => { this.s.set(v); this.companies = csv(v.hybrid_rules.approval_companies); });
    this.api.get('/automation/preview', { limit: 30 }).subscribe(p => this.preview.set(p));
  }
  weightSum(): number { const w = this.s()?.match_weights ?? {}; return this.weightKeys.reduce((a, k) => a + Number(w[k] || 0), 0); }
  save(): void {
    const v = { ...this.s() };
    delete v.updated_at;
    v.hybrid_rules = { ...v.hybrid_rules, approval_companies: fromCsv(this.companies) };
    v.match_weights = Object.fromEntries(this.weightKeys.map(k => [k, Number(v.match_weights[k] || 0)]));
    if (v.per_company_daily_limit === '' || v.per_company_daily_limit === undefined) v.per_company_daily_limit = null;
    this.api.patch('/settings', v).subscribe({ next: () => { this.notify.ok('Saved: applies to the next search and run'); this.load(); }, error: e => this.notify.err(e) });
  }
  pause(on: boolean): void { this.api.post(`/settings/automation/${on ? 'pause' : 'resume'}`).subscribe(() => this.load()); }
  reset(): void { if (confirm('Reset all auto-apply settings to their defaults?')) this.api.post('/settings/reset').subscribe(() => this.load()); }
  sendAlert(): void {
    this.sending.set(true);
    this.api.post('/notifications/job-alerts/send').subscribe({
      next: r => {
        this.notify.ok(r.status === 'SENT'
          ? `Sent ${r.jobs} job${r.jobs === 1 ? '' : 's'}. Email: ${pretty(r.email)}, WhatsApp: ${pretty(r.whatsapp)}`
          : 'No new matching jobs to send right now');
        this.sending.set(false);
      },
      error: e => { this.notify.err(e); this.sending.set(false); },
    });
  }
  testEmail(): void { this.api.post('/notifications/test-email').subscribe(r => this.notify.ok(`Test email: ${pretty(r.status)}`)); }
}
