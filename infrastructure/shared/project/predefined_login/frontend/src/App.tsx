// Editable entry composition: use application.tsx/pages/ as the starting points; adapt to source navigation.
import { BrowserRouter } from 'react-router-dom';
import { SessionProvider } from './auth/SessionProvider';
import { ApplicationRoot } from './auth/ApplicationRoot';
export function App() { return <BrowserRouter><SessionProvider><ApplicationRoot/></SessionProvider></BrowserRouter>; }
