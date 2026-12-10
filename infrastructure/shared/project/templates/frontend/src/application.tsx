// Application-owned extension point: add the business shell, menus and routes here.
import { Link, Route, Routes } from 'react-router-dom';
import { appMenu, appRoutes, routePath } from './navigation';
import type { MenuEntry } from './navigation';

function NavigationItems({ entries }: { entries: readonly MenuEntry[] }) {
  return <ul>{entries.map(entry => <li key={entry.id}>
    {entry.routeId ? <Link to={routePath(entry.routeId)}>{entry.label}</Link> : <span>{entry.label}</span>}
    {entry.children?.length ? <NavigationItems entries={entry.children} /> : null}
  </li>)}</ul>;
}
export function Application({ hideDefaultNavigation = false }: { hideDefaultNavigation?: boolean } = {}) {
  return <div>
    {!hideDefaultNavigation && <header style={{display:'flex',gap:16,padding:16,alignItems:'center'}}>
      <nav><NavigationItems entries={appMenu} /></nav>
    </header>}
    <Routes>{appRoutes.map(({ id, path, component: Page }) =>
      <Route key={id} path={path} element={<Page />} />)}
      <Route path="*" element={<main><h1>页面不存在</h1><Link to="/">返回首页</Link></main>}/>
    </Routes>
  </div>;
}
