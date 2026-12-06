import { Component, inject, OnInit, signal } from '@angular/core';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { ApiService } from '../../core/api.service';
import { PublicLayoutComponent } from './public-layout.component';

interface SiteInfo { name: string; contact_email: string | null; ai_provider: string | null; }

/** Privacy Policy and Terms of Use (route data: { page: 'privacy' | 'terms' }). Plain language on purpose. */
@Component({
  selector: 'app-legal',
  standalone: true,
  imports: [RouterLink, PublicLayoutComponent],
  template: `
  <app-public-layout><article>
    @if (page === 'privacy') {
      <h1>Privacy Policy</h1>
      <p class="muted">Last updated: 6 December 2026</p>
      <p>This policy explains what LOJOB stores about you, why, who it is shared with, and your rights. It is written
        to meet India's Digital Personal Data Protection Act 2023 and the EU GDPR.</p>

      <h2>What we store</h2>
      <ul>
        <li><b>Account:</b> your name, email and a securely hashed password (we can't read it).</li>
        <li><b>Profile and resumes:</b> the resume files you upload and the details read from them (experience,
          skills, education, contact details), your job preferences and your Answer Bank. Resume files, phone
          number, salary and answers are encrypted at rest.</li>
        <li><b>Job activity:</b> jobs found for you, match scores, cover letters, applications and their evidence
          (for example a screenshot of the confirmation page).</li>
        <li><b>Connections you choose to add:</b> your email account's app password (to read job alerts and send
          applications) and your WhatsApp number with its CallMeBot key. These are encrypted, and you can remove
          them at any time.</li>
        <li><b>Security logs:</b> sign-ins and important account actions, with the IP address.</li>
      </ul>

      <h2>Why we use it</h2>
      <p>Only to provide the service you asked for: find matching jobs, score them, write cover letters, apply where
        the site allows it, and notify you. We don't sell your data and we don't show ads.</p>

      <h2>Who it is shared with</h2>
      <ul>
        <li><b>Employers you apply to:</b> your resume and the answers needed for that application.</li>
        @if (site()?.ai_provider) {
          <li><b>AI provider ({{ site()?.ai_provider }}):</b> resume text and job descriptions are sent to it to
            analyse matches and write cover letters. Free AI plans may use submitted data to improve their
            products, so don't put anything in your profile you wouldn't want processed that way.</li>
        }
        <li><b>Email delivery:</b> our mail provider delivers account emails and alerts to you.</li>
        <li><b>WhatsApp alerts (optional):</b> if you connect WhatsApp, alert text is sent through CallMeBot to
          your own number.</li>
        <li><b>Hosting:</b> our servers and backups, run by our hosting providers.</li>
      </ul>

      <h2>How long we keep it</h2>
      <p>As long as your account exists. When you delete your account, your data and files are deleted
        immediately (security logs keep only that the deletion happened).</p>

      <h2>Your rights</h2>
      <p>On your <a routerLink="/account">Account</a> page you can download all your data (a ZIP file) or delete
        your account. You can correct your details at any time on your Profile page.
        @if (site()?.contact_email) { For anything else, email <a [href]="'mailto:' + site()?.contact_email">{{ site()?.contact_email }}</a>. }</p>
    } @else {
      <h1>Terms of Use</h1>
      <p class="muted">Last updated: 6 December 2026</p>
      <p>By creating an account you agree to these terms. If you don't agree, please don't use LOJOB.</p>

      <h2>What LOJOB does</h2>
      <p>LOJOB finds jobs, scores them against your profile, writes cover letters, and applies for you on sites that
        allow automated applications. For other sites it sends you the job so you can apply yourself.</p>

      <h2>Your responsibilities</h2>
      <ul>
        <li>Everything in your profile must be true. You confirm (verify) it before anything is sent, and you are
          responsible for applications sent with it.</li>
        <li>Keep your password safe. Use LOJOB only for your own job search.</li>
        <li>Check your settings. New accounts start in practice mode (nothing is submitted) until you switch it off.</li>
      </ul>

      <h2>What we never do</h2>
      <ul>
        <li>We never invent skills, experience or answers.</li>
        <li>We never bypass CAPTCHAs, sign-in pages or other protections, and we don't automate sites that forbid it.</li>
        <li>We never report an application as submitted without proof.</li>
      </ul>

      <h2>No guarantees</h2>
      <p>We work hard to make LOJOB reliable, but job sites change and mistakes can happen. LOJOB is provided "as is"
        and we can't promise interviews or job offers. To the extent the law allows, we aren't liable for lost
        opportunities or indirect losses.</p>

      <h2>Ending your account</h2>
      <p>You can delete your account at any time from your <a routerLink="/account">Account</a> page. We may suspend
        accounts that misuse the service (for example, false profiles or mass spamming of employers).</p>

      <h2>Changes</h2>
      <p>If we change these terms in a way that matters, we'll tell you by email or in the app before the change
        takes effect.
        @if (site()?.contact_email) { Questions: <a [href]="'mailto:' + site()?.contact_email">{{ site()?.contact_email }}</a>. }</p>
    }
  </article></app-public-layout>`,
  styles: [`
    article { max-width: 760px; margin: 0 auto; background: #fff; border: 1px solid var(--jb-border); border-radius: 14px;
      padding: 32px 36px; line-height: 1.65; color: #344054; }
    h1 { margin: 0 0 4px; color: var(--jb-text); } h2 { font-size: 18px; margin: 26px 0 8px; color: var(--jb-text); }
    ul { padding-left: 20px; } li { margin: 6px 0; }
    @media (max-width: 600px) { article { padding: 22px 18px; } }
  `],
})
export class LegalComponent implements OnInit {
  private api = inject(ApiService);
  page = inject(ActivatedRoute).snapshot.data['page'] as 'privacy' | 'terms';
  site = signal<SiteInfo | null>(null);

  ngOnInit(): void { this.api.get<SiteInfo>('/site').subscribe(s => this.site.set(s)); }
}
