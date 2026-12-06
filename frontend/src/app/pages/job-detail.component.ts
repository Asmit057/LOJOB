import { Component, inject, Input, OnInit, signal } from '@angular/core';
import { Router } from '@angular/router';
import { ApiService } from '../core/api.service';
import { Notify, pretty, STATUS_COLORS, UI } from '../core/ui';

@Component({
  selector: 'app-job-detail',
  standalone: true,
  imports: [UI],
  template: `
  @if (job(); as j) {
    <div class="page-head">
      <div><h1>{{ j.title }}</h1><p class="muted">{{ j.company_name }} · {{ j.location || 'Location not stated' }} · via {{ j.source_key }}
        @for (o of j.also_on; track o.original_url) { · also on <a [href]="o.original_url" target="_blank" rel="noopener">{{ o.source_key }}</a> }</p></div>
      <div class="actions">
        <a mat-stroked-button [href]="j.original_url" target="_blank" rel="noopener"><mat-icon>open_in_new</mat-icon> Original listing</a>
        <button mat-stroked-button (click)="tailor()"><mat-icon>description</mat-icon> Tailored resume</button>
        <button mat-flat-button color="primary" (click)="apply()" [disabled]="j.automation?.outcome === 'BLOCKED'">
          <mat-icon>send</mat-icon> {{ j.auto_apply_supported ? 'Apply' : 'Apply yourself (kit)' }}</button>
      </div>
    </div>

    @if (j.automation; as a) {
      <mat-card class="decision {{ colors[a.outcome] }}"><mat-card-content>
        <b>Auto-apply would: {{ pretty(a.outcome) }}</b>
        <ul>@for (r of a.reasons; track r) { <li>{{ r }}</li> }</ul>
      </mat-card-content></mat-card>
    }

    @if (j.match; as m) {
      <mat-card>
        <mat-card-header><mat-card-title>{{ m.score }}% match <span class="muted small">({{ m.confidence?.toLowerCase() }} confidence)</span></mat-card-title>
          <mat-card-subtitle>Weighted by your settings; parts with no information aren't counted.</mat-card-subtitle></mat-card-header>
        <mat-card-content>
          <table class="simple full">
            @for (c of components(m); track c.key) {
              <tr><td><b>{{ c.label }}</b> <span class="muted small">(weight {{ c.weight }})</span></td>
                <td style="width:40%"><mat-progress-bar mode="determinate" [value]="(c.score ?? 0) * 100" /></td>
                <td>{{ c.score === null ? 'not counted' : ((c.score * 100 | number:'1.0-0') + '% · +' + (c.points ?? 0) + ' pts') }}</td></tr>
              <tr><td colspan="3" class="small muted">{{ c.summary }}</td></tr>
            }
          </table>
          <div class="grid2">
            <div><h3>Strengths</h3><ul>@for (h of m.highlights; track h) { <li>{{ h }}</li> }</ul></div>
            <div><h3>Gaps</h3><ul>@for (g of m.gaps; track g) { <li>{{ g }}</li> } @empty { <li>None found</li> }</ul></div>
          </div>
          <p><b>Matched skills:</b> {{ m.matched_skills.join(', ') || '—' }}<br>
            <b>Missing required:</b> {{ m.missing_skills.join(', ') || '—' }}<br>
            <b>Missing nice-to-have:</b> {{ m.missing_preferred_skills.join(', ') || '—' }}<br>
            <b>Experience:</b> {{ pretty(m.experience_fit) }} · <b>Location:</b> {{ pretty(m.location_fit) }} · <b>Education:</b> {{ pretty(m.education_fit) }}</p>
          @if (m.requirements?.responsibilities?.length) {
            <h3>Responsibilities</h3><ul>@for (r of m.requirements.responsibilities; track r) { <li>{{ r }}</li> }</ul> }
          <button mat-button (click)="rescore()"><mat-icon>refresh</mat-icon> Re-score</button>
        </mat-card-content>
      </mat-card>
    }

    <mat-card><mat-card-header><mat-card-title>Cover letter</mat-card-title>
      <mat-card-subtitle>Written from your verified profile only. Used in applications and job alerts.</mat-card-subtitle></mat-card-header>
      <mat-card-content>
        @if (letter(); as l) {
          <pre class="desc letter">{{ l.cover_letter }}</pre>
          @if (l.method === 'template') { <p class="small muted">Written from a template (AI was off or its text couldn't be checked against your profile).</p> }
          <div class="actions">
            <button mat-stroked-button (click)="copyLetter()"><mat-icon>content_copy</mat-icon> Copy</button>
            <button mat-button (click)="loadLetter(true)" [disabled]="letterBusy()"><mat-icon>refresh</mat-icon> Write a new one</button>
          </div>
        } @else {
          <button mat-stroked-button (click)="loadLetter(false)" [disabled]="letterBusy()"><mat-icon>edit_note</mat-icon>
            {{ letterBusy() ? 'Writing…' : 'Show cover letter' }}</button>
        }
      </mat-card-content></mat-card>

    <mat-card><mat-card-header><mat-card-title>Description</mat-card-title>
      <mat-card-subtitle>From the source (shown as plain text)</mat-card-subtitle></mat-card-header>
      <mat-card-content><pre class="desc">{{ j.description || 'No description provided by the source.' }}</pre></mat-card-content></mat-card>
    <button mat-button color="warn" (click)="dismiss()"><mat-icon>visibility_off</mat-icon> Not interested</button>
  }`,
  styles: [`.decision.good { border-left: 4px solid #2e7d32; } .decision.warn { border-left: 4px solid #ef6c00; }
    .decision.bad { border-left: 4px solid #c62828; } .decision.info { border-left: 4px solid #1565c0; }
    .letter { background: #fafbfc; border: 1px solid var(--jb-border); border-radius: 10px; padding: 16px; }
    .actions { display: flex; gap: 8px; }
    .desc { white-space: pre-wrap; font-family: inherit; max-height: 480px; overflow: auto; }`],
})
export class JobDetailComponent implements OnInit {
  @Input() id!: string;
  private api = inject(ApiService);
  private notify = inject(Notify);
  private router = inject(Router);
  pretty = pretty;
  colors = STATUS_COLORS;
  job = signal<any>(null);
  letter = signal<{ cover_letter: string; method: string } | null>(null);
  letterBusy = signal(false);

  ngOnInit(): void { this.load(); }
  load(): void { this.api.get(`/jobs/${this.id}`).subscribe({ next: j => this.job.set(j), error: e => this.notify.err(e) }); }
  loadLetter(fresh: boolean): void {
    this.letterBusy.set(true);
    const path = `/jobs/${this.id}/cover-letter`;
    (fresh ? this.api.post(path) : this.api.get(path)).subscribe({
      next: l => { this.letter.set(l); this.letterBusy.set(false); },
      error: e => { this.notify.err(e); this.letterBusy.set(false); },
    });
  }
  copyLetter(): void {
    navigator.clipboard.writeText(this.letter()?.cover_letter ?? '').then(() => this.notify.ok('Copied'));
  }
  components(m: any): any[] { return Object.entries(m.components).map(([key, c]: any) => ({ key, ...c })); }
  apply(): void {
    this.api.post(`/jobs/${this.id}/apply`, { run_now: false }).subscribe({
      next: a => { this.notify.ok(a.status === 'ASSISTED' ? 'Added: use the kit to apply yourself' : 'Queued: it will be submitted on the next run'); this.router.navigate(['/applications']); },
      error: e => this.notify.err(e),
    });
  }
  tailor(): void {
    this.api.post(`/jobs/${this.id}/tailored-resume`).subscribe({
      next: g => this.api.open(`/resumes/generated/${g.id}/preview`), error: e => this.notify.err(e),
    });
  }
  rescore(): void { this.api.post(`/jobs/${this.id}/rescore`).subscribe({ next: j => this.job.set({ ...this.job(), ...j }), error: e => this.notify.err(e) }); }
  dismiss(): void { this.api.patch(`/jobs/${this.id}/status`, { status: 'DISMISSED' }).subscribe(() => this.router.navigate(['/jobs'])); }
}
