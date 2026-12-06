import { Component, inject } from '@angular/core';
import { RouterLink } from '@angular/router';
import { MatButtonModule } from '@angular/material/button';
import { MatIconModule } from '@angular/material/icon';
import { AuthService } from '../../core/auth';
import { PublicLayoutComponent } from './public-layout.component';

@Component({
  selector: 'app-home',
  standalone: true,
  imports: [RouterLink, MatButtonModule, MatIconModule, PublicLayoutComponent],
  template: `
  <app-public-layout>
    <section class="hero">
      <h1>Find jobs that fit you. <span>Apply automatically.</span></h1>
      <p>LOJOB searches company career sites and job boards for roles that match your profile, writes a cover letter
        for each one, and applies for you where that's allowed. Everything else comes to your email or WhatsApp,
        ready to apply in a minute.</p>
      <div class="cta">
        @if (auth.loggedIn()) {
          <a mat-flat-button color="primary" routerLink="/dashboard">Open your dashboard</a>
        } @else {
          <a mat-flat-button color="primary" routerLink="/signup">Sign up free</a>
          <a mat-stroked-button routerLink="/login">Log in</a>
        }
      </div>
      <p class="small muted">Free to use. India and remote jobs.</p>
    </section>

    <section>
      <h2>How it works</h2>
      <div class="steps">
        @for (s of steps; track s.title; let i = $index) {
          <div class="step"><span class="num">{{ i + 1 }}</span><h3>{{ s.title }}</h3><p>{{ s.text }}</p></div>
        }
      </div>
    </section>

    <section>
      <h2>What you get</h2>
      <div class="features">
        @for (f of features; track f.title) {
          <div class="feature"><mat-icon>{{ f.icon }}</mat-icon><div><h3>{{ f.title }}</h3><p>{{ f.text }}</p></div></div>
        }
      </div>
    </section>

    <section class="honest">
      <mat-icon>verified_user</mat-icon>
      <div><h3>Honest by design</h3>
        <p>LOJOB only uses facts you verified: it never invents skills or experience. It never bypasses CAPTCHAs or
          logins, and it never says "applied" without proof. Sites like LinkedIn, Naukri and Workday don't allow
          automated applications, so those jobs are sent to you instead.</p></div>
    </section>
  </app-public-layout>`,
  styles: [`
    section { margin-bottom: 56px; }
    .hero { text-align: center; padding: 24px 0 8px; }
    .hero h1 { font-size: 44px; line-height: 1.12; font-weight: 800; margin: 0 auto 18px; max-width: 760px; }
    .hero h1 span { color: var(--mat-sys-primary); }
    .hero p { font-size: 17px; line-height: 1.6; max-width: 680px; margin: 0 auto; color: #475467; }
    .cta { display: flex; gap: 12px; justify-content: center; margin: 28px 0 12px; }
    .cta a { height: 46px; padding: 0 26px; font-size: 15px; }
    h2 { font-size: 24px; text-align: center; margin: 0 0 24px; }
    .steps { display: grid; grid-template-columns: repeat(3, 1fr); gap: 18px; }
    .step, .feature, .honest { background: #fff; border: 1px solid var(--jb-border); border-radius: 14px; padding: 22px; }
    .num { display: inline-grid; place-items: center; width: 30px; height: 30px; border-radius: 50%; font-weight: 700;
      background: var(--jb-primary-soft); color: var(--jb-primary); }
    .step h3, .feature h3, .honest h3 { margin: 12px 0 6px; font-size: 16px; }
    .feature h3, .honest h3 { margin-top: 0; }
    .step p, .feature p, .honest p { margin: 0; color: #475467; line-height: 1.55; font-size: 14.5px; }
    .features { display: grid; grid-template-columns: repeat(3, 1fr); gap: 18px; }
    .feature, .honest { display: flex; gap: 14px; align-items: flex-start; }
    .feature mat-icon, .honest mat-icon { color: var(--jb-primary); flex: none; }
    .honest { max-width: 820px; margin: 0 auto 24px; }
    @media (max-width: 860px) { .steps, .features { grid-template-columns: 1fr; } .hero h1 { font-size: 32px; } }
  `],
})
export class HomeComponent {
  auth = inject(AuthService);
  steps = [
    { title: 'Upload your resume', text: 'LOJOB reads it and fills in your profile. You check it and confirm.' },
    { title: 'Tell it what you want', text: 'Job titles, cities or remote, salary. A short setup takes about 5 minutes.' },
    { title: 'Let it work', text: 'It searches every few hours, applies where allowed and sends you the rest.' },
  ];
  features = [
    { icon: 'travel_explore', title: '15 job sources', text: 'Company career sites (Greenhouse, Lever, Workday and more), job APIs, and your LinkedIn/Naukri alerts.' },
    { icon: 'insights', title: 'A clear match score', text: 'Every job gets a score with the reasons: matching and missing skills, experience and location.' },
    { icon: 'send', title: 'Automatic applications', text: 'Fills and submits application forms and email applications for you, with proof of each one.' },
    { icon: 'edit_note', title: 'A cover letter for every job', text: 'Written from your verified profile, so it never claims something you didn’t do.' },
    { icon: 'notifications_active', title: 'Email and WhatsApp alerts', text: 'Jobs you have to apply to yourself, plus "you applied" confirmations.' },
    { icon: 'description', title: 'Your resume, your way', text: 'Send your original resume as it is, or a version tailored to each job.' },
  ];
}
