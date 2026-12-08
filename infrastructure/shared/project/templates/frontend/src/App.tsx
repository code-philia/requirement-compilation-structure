// Editable entry composition: use application.tsx/pages/ as the starting points; adapt to source navigation.
import { BrowserRouter, useLocation } from 'react-router-dom';
import { Application } from './application';
import { currentOwnedFrame, EmbeddedDocument, frameRequest } from './frame-routing';

function ApplicationRoot() {
  const { search } = useLocation();
  const frame = frameRequest(search, currentOwnedFrame());
  return frame ? <EmbeddedDocument mode={frame.mode} /> : <Application />;
}

export function App() {
  return <BrowserRouter><ApplicationRoot /></BrowserRouter>;
}
