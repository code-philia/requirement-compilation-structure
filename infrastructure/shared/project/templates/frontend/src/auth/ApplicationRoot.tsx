import { Button, Spin } from '@arco-design/web-react';
import { Navigate, useLocation, useRoutes } from 'react-router-dom';
import { publicRoutes } from '../public-routes';
import { Application } from '../application';
import { currentOwnedFrame, EmbeddedDocument, frameRequest } from '../frame-routing';
import { LoginPage } from './LoginPage';
import { useSession } from './SessionProvider';
function destination(value:unknown):string {
  if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//') || /[\\\s]/.test(value)) return '/';
  try { const url=new URL(value,window.location.origin); return url.origin===window.location.origin && url.pathname!=='/login' ? url.pathname+url.search+url.hash : '/'; } catch { return '/'; }
}
export function ApplicationRoot() {
  const session=useSession(); const location=useLocation(); const publicPage=useRoutes(publicRoutes);
  const ownedFrame = currentOwnedFrame();
  const frame = frameRequest(location.search, ownedFrame);
  if (!frame && publicPage && location.pathname!=='/' && location.pathname!=='/login') return publicPage;
  if (session.status==='loading') return <main aria-label="恢复会话"><Spin tip="正在恢复会话" /></main>;
  if (session.status==='error') return <main role="alert">无法连接服务器。<Button onClick={()=>void session.restore()}>重试</Button></main>;
  if (session.status==='anonymous' && ownedFrame !== undefined) return <main role="alert">请在主页面重新登录。</main>;
  if (session.status==='anonymous') return location.pathname==='/login' ? <LoginPage/> : <Navigate to="/login" replace state={{from:location.pathname+location.search+location.hash}}/>;
  if (frame) return <EmbeddedDocument mode={frame.mode}/>;
  if (location.pathname==='/login') return <Navigate to={destination((location.state as {from?:unknown}|null)?.from)} replace/>;
  return <Application/>;
}
