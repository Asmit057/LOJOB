import { HttpClient, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable } from 'rxjs';

/** Thin wrapper over the LOJOB REST API (/api/v1). */
@Injectable({ providedIn: 'root' })
export class ApiService {
  private http = inject(HttpClient);
  readonly base = '/api/v1';

  get<T = any>(path: string, params?: Record<string, any>): Observable<T> {
    return this.http.get<T>(this.base + path, { params: this.params(params) });
  }
  post<T = any>(path: string, body: any = {}, params?: Record<string, any>): Observable<T> {
    return this.http.post<T>(this.base + path, body, { params: this.params(params) });
  }
  patch<T = any>(path: string, body: any): Observable<T> {
    return this.http.patch<T>(this.base + path, body);
  }
  put<T = any>(path: string, body: any): Observable<T> {
    return this.http.put<T>(this.base + path, body);
  }
  delete<T = any>(path: string, body?: any): Observable<T> {
    return this.http.delete<T>(this.base + path, { body });
  }
  upload<T = any>(path: string, form: FormData): Observable<T> {
    return this.http.post<T>(this.base + path, form);
  }
  /** Download a file with auth headers and hand it to the browser. */
  download(path: string, filename: string): void {
    this.http.get(this.base + path, { responseType: 'blob' }).subscribe(blob => {
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = filename; a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
  }
  /** Open an authenticated resource (preview/evidence) in a new tab. */
  open(path: string): void {
    this.http.get(this.base + path, { responseType: 'blob' }).subscribe(blob => {
      window.open(URL.createObjectURL(blob), '_blank');
    });
  }

  private params(p?: Record<string, any>): HttpParams | undefined {
    if (!p) return undefined;
    let hp = new HttpParams();
    for (const [k, v] of Object.entries(p)) {
      if (v !== null && v !== undefined && v !== '') hp = hp.set(k, String(v));
    }
    return hp;
  }
}

/** Turn an API error into a readable message. */
export function errorText(err: any): string {
  const d = err?.error?.detail;
  if (!d) return err?.message ?? 'Something went wrong';
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((x: any) => `${(x.loc || []).slice(-1)[0] ?? ''}: ${x.msg}`).join('; ');
  if (d.message) return d.message + (d.reasons ? ': ' + d.reasons.join('; ') : '');
  return JSON.stringify(d);
}
