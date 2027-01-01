import { fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import { fetch as expoFetch } from 'expo/fetch';
import * as SecureStore from 'expo-secure-store';

jest.mock('expo/fetch', () => ({ fetch: jest.fn() }));
jest.mock('@expo/vector-icons', () => ({ Ionicons: () => null }));
jest.mock('expo-secure-store', () => ({
  isAvailableAsync: async () => true,
  getItemAsync: jest.fn(),
  setItemAsync: jest.fn(),
  deleteItemAsync: jest.fn(),
}));

test('preview discards sessions for other servers and checks the tunnel before login', async () => {
  const previous = process.env.EXPO_PUBLIC_SCANNER_PREVIEW;
  process.env.EXPO_PUBLIC_SCANNER_PREVIEW = 'true';
  try {
    const { AuthProvider, useAuth } = jest.requireActual<typeof import('@/auth/AuthContext')>('@/auth/AuthContext');
    const { LoginScreen } = jest.requireActual<typeof import('@/features/auth/LoginScreen')>('@/features/auth/LoginScreen');
    function Gate() {
      const { isRestoring, user } = useAuth();
      return isRestoring || user ? null : <LoginScreen />;
    }
    jest.mocked(SecureStore.getItemAsync)
      .mockResolvedValueOnce('https://old.trycloudflare.com/api')
      .mockResolvedValueOnce(JSON.stringify({
        server: 'https://other.trycloudflare.com/api', token: 'old', expiresAt: null,
        refreshToken: 'old-refresh', refreshExpiresAt: '2099-01-01', remember: true,
        user: { role: 'Staff' },
      }));
    await render(<AuthProvider><Gate /></AuthProvider>);
    await fireEvent.press(await screen.findByText('PREVIEW · CHANGE SERVER'));
    expect(expoFetch).not.toHaveBeenCalled();
    expect(SecureStore.deleteItemAsync).toHaveBeenCalledWith('code-nexus.preview-session');
    expect(screen.queryByLabelText('Password')).toBeNull();
    jest.mocked(expoFetch).mockResolvedValueOnce({
      status: 401, headers: { get: () => '1' }, json: async () => ({ message: 'Unauthenticated.' }),
    } as unknown as Awaited<ReturnType<typeof expoFetch>>);
    await fireEvent.changeText(screen.getByLabelText('Tunnel address'), 'new.trycloudflare.com');
    await fireEvent.press(screen.getByText('Test and save server'));
    await waitFor(() => expect(screen.getByLabelText('Password')).toBeTruthy());
    expect(SecureStore.setItemAsync).toHaveBeenCalledWith(
      'code-nexus.preview-server', 'https://new.trycloudflare.com/api',
    );
  } finally {
    if (previous === undefined) delete process.env.EXPO_PUBLIC_SCANNER_PREVIEW;
    else process.env.EXPO_PUBLIC_SCANNER_PREVIEW = previous;
  }
});
