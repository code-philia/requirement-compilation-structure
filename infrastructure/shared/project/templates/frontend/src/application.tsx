// Application-owned extension point: add the business shell, menus and routes here.
// BrowserRouter and SessionProvider already exist above this component.
import { useState } from 'react';
import { Button } from '@arco-design/web-react';
import { Link, Route, Routes } from 'react-router-dom';
import { useSession } from './auth/SessionProvider';
import { HomePage } from './pages/HomePage';
export function Application() {
  const {user,logout}=useSession(); const [error,setError]=useState('');
  return <div>
    <header style={{display:'flex',gap:16,padding:16,alignItems:'center'}}>
      <Link to="/">首页</Link><span>{user?.displayName}</span>
      <Button onClick={()=>{setError(''); void logout().catch(()=>setError('退出失败，请重试'));}}>退出登录</Button>
      {error && <span role="alert">{error}</span>}
    </header>
    <Routes><Route path="/" element={<HomePage/>}/><Route path="*" element={<main><h1>页面不存在</h1><Link to="/">返回首页</Link></main>}/></Routes>
  </div>;
}
