import { createContext, useCallback, useContext, useEffect, useState, useRef, type ReactNode } from 'react';
import { apiRequest, HttpError, setSession, type Principal, type Session } from './client';
type State = {status:'loading'|'anonymous'|'error'; user:null} | {status:'authenticated'; user:Principal};
type Context = State & { login:(username:string,password:string)=>Promise<void>; logout:()=>Promise<void>; restore:()=>Promise<void> };
const SessionContext = createContext<Context | null>(null);
export function SessionProvider({children}:{children:ReactNode}) {
  const revision=useRef(0);
  const [state,update] = useState<State>({status:'loading',user:null});
  const accept = useCallback((session:Session | null) => {
    setSession(session);
    update(session ? {status:'authenticated',user:session.user} : {status:'anonymous',user:null});
  },[]);
  const restore = useCallback(async () => {
    const request=++revision.current;
    update({status:'loading',user:null});
    try { const session=await apiRequest<Session>('/api/auth/me'); if(request===revision.current) accept(session); }
    catch(error) { if(request!==revision.current) return; if (error instanceof HttpError && error.status===401) accept(null); else update({status:'error',user:null}); }
  },[accept]);
  useEffect(() => { void restore(); const expired=()=>{++revision.current; accept(null);}; window.addEventListener('app:session-expired',expired); return ()=>{++revision.current; window.removeEventListener('app:session-expired',expired);}; },[restore,accept]);
  const login = async (username:string,password:string) => {
    const request=++revision.current;
    const session=await apiRequest<Session>('/api/auth/login',{method:'POST',body:JSON.stringify({username,password})});
    if(request===revision.current) accept(session);
  };
  const logout = async () => {
    ++revision.current;
    try { await apiRequest('/api/auth/logout',{method:'POST'}); accept(null); }
    catch(error) { if (error instanceof HttpError && error.status===401) accept(null); else throw error; }
  };
  return <SessionContext.Provider value={{...state,login,logout,restore}}>{children}</SessionContext.Provider>;
}
export function useSession() { const value=useContext(SessionContext); if (!value) throw new Error('SessionProvider is required'); return value; }
