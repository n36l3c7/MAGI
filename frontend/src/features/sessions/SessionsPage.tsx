import { Route, Routes } from 'react-router-dom';
import { NotFoundPage } from '../../app/pages';
import { ChatPage } from './ChatPage';
import { NewSessionPage } from './NewSessionPage';
import { RecentSessions } from './RecentSessions';
import { SessionListPage } from './SessionListPage';
import { TemplatesPage } from '../templates/TemplatesPage';

/** The Sessions section: list, new session and chat, under `/sessions`. */
export function SessionsPage() {
  return (
    <>
      <RecentSessions />
      <Routes>
        <Route index element={<SessionListPage />} />
        <Route path="new" element={<NewSessionPage />} />
        <Route path="templates" element={<TemplatesPage />} />
        <Route path=":id" element={<ChatPage />} />
        <Route path="*" element={<NotFoundPage />} />
      </Routes>
    </>
  );
}
