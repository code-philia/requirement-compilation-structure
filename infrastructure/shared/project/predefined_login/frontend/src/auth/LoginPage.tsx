import { useState, type FormEvent } from 'react';
import { Button, Input, Typography } from '@arco-design/web-react';
import { Link } from 'react-router-dom';
import { loginAppearance as labels } from '../auth-options';
import { HttpError } from './client';
import { useSession } from './SessionProvider';
export function LoginPage() {
  const {login}=useSession();
  const [username,setUsername]=useState(''); const [password,setPassword]=useState('');
  const [busy,setBusy]=useState(false); const [error,setError]=useState('');
  async function submit(event:FormEvent) {
    event.preventDefault(); if (busy) return; setBusy(true); setError('');
    try { await login(username,password); }
    catch(error) { setError(error instanceof HttpError && error.status===401 ? '账号或密码错误' : '登录失败，请稍后重试'); }
    finally { setBusy(false); }
  }
  return <main style={{maxWidth:360,margin:'12vh auto',padding:24}}>
    <Typography.Title heading={3}>{labels.title}</Typography.Title>
    <form onSubmit={submit}>
      <label htmlFor="auth-username">{labels.username}</label>
      <Input id="auth-username" aria-label={labels.username} autoComplete="username" value={username} onChange={setUsername} style={{marginBottom:16}} />
      <label htmlFor="auth-password">{labels.password}</label>
      <Input.Password id="auth-password" aria-label={labels.password} autoComplete="current-password" value={password} onChange={setPassword} style={{marginBottom:16}} />
      {error && <p role="alert">{error}</p>}
      <Button htmlType="submit" type="primary" long loading={busy} disabled={!username.trim() || !password}>{labels.submit}</Button>
    </form>
    <nav>{labels.links.map(link=><Link key={link.to} to={link.to} style={{marginRight:16}}>{link.label}</Link>)}</nav>
  </main>;
}
