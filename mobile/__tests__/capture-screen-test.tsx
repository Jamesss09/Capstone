import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';

import { CaptureScreen, sheetGuide } from '@/features/scanner/CaptureScreen';

const mockBack = jest.fn();
const mockPush = jest.fn();
const mockTakePicture = jest.fn();
const mockPersist = jest.fn();
let mockReady: () => void;
let mockQuality: (event: { nativeEvent: { state: string } }) => void;

jest.mock('@expo/vector-icons', () => ({
  Ionicons: () => null,
}));

jest.mock('expo-router', () => ({
  useIsFocused: () => true,
  useRouter: () => ({ back: mockBack, push: mockPush }),
}));

jest.mock('@/features/scanner/ScannerWorkflowContext', () => ({
  useScannerWorkflow: () => ({
    applicant: null,
    setPhoto: jest.fn(),
    setSource: jest.fn(),
  }),
}));

jest.mock('expo-camera', () => ({
  CameraView: ({ ref, onCameraReady, onSheetQuality }: {
    ref: { current: unknown }; onCameraReady: () => void; onSheetQuality: typeof mockQuality;
  }) => {
    mockQuality = onSheetQuality;
    ref.current = { takePictureAsync: mockTakePicture };
    mockReady = onCameraReady;
    return null;
  },
  useCameraPermissions: () => [
    { granted: true, canAskAgain: true },
    jest.fn(),
    jest.fn(),
  ],
}));

jest.mock('expo-file-system', () => ({
  File: class {
    size: number;
    constructor(uri: string) { this.size = uri === 'large.jpg' ? 11000000 : 4000000; }
  },
}));

jest.mock('@/features/scanner/answerSheetPhoto', () => ({
  persistAnswerSheetPhoto: (uri: string) => mockPersist(uri),
}));

describe('<CaptureScreen />', () => {
  test('renders the capture workflow and Back action', async () => {
    await render(<CaptureScreen />);

    expect(screen.getByText('Step 1 of 4')).toBeTruthy();
    expect(screen.getByText('Scan Answer Sheet')).toBeTruthy();
    expect(screen.getByText(/Checking quality/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Capture answer sheet' })).toBeDisabled();
    const backButton = screen.getByRole('button', { name: 'Back to Scanner Home' });
    expect(backButton).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Sign Out' })).toBeNull();

    await fireEvent.press(backButton);
    expect(mockBack).toHaveBeenCalledTimes(1);
  });

  test('shows measured feedback and clears green when the stream stops', async () => {
    jest.useFakeTimers();
    try {
      await render(<CaptureScreen />);
      await act(async () => mockReady());
      await act(async () => mockQuality({ nativeEvent: { state: 'dark' } }));
      expect(screen.getByText(/Too dark/)).toHaveStyle({ color: '#FF6868' });
      await act(async () => mockQuality({ nativeEvent: { state: 'ready' } }));
      expect(screen.getByText(/Ready to capture/)).toHaveStyle({ color: '#4ADE80' });
      await act(async () => { jest.advanceTimersByTime(2500); });
      expect(screen.getByText(/Live check unavailable/)).toBeTruthy();
    } finally {
      jest.useRealTimers();
    }
  });

  test.each([[360, 640], [390, 430], [768, 800]])('fits the sheet in a %i × %i preview', (w, h) => {
    const guide = sheetGuide(w, h);
    const imageWidth = Math.min(w, h * 0.75);
    const coverage = guide.width * guide.height / (imageWidth ** 2 / 0.75);
    expect(coverage).toBeGreaterThanOrEqual(0.7);
    expect(coverage).toBeLessThanOrEqual(0.8);
    expect(guide.width / guide.height).toBeCloseTo(2404 / 3328);
    expect(guide.left).toBeGreaterThan(0);
    expect(guide.top).toBeGreaterThan(0);
  });

  test('waits for readiness and retries oversized photos before starting a submission', async () => {
    mockTakePicture.mockResolvedValueOnce({ uri: 'large.jpg' }).mockResolvedValueOnce({ uri: 'ok.jpg' });
    mockPersist.mockResolvedValue('cache/ok.jpg');
    await render(<CaptureScreen />);
    await fireEvent(screen.getByTestId('camera-viewport'), 'layout', {
      nativeEvent: { layout: { width: 360, height: 640 } },
    });
    const shutter = screen.getByLabelText('Capture answer sheet');
    expect(shutter).toBeDisabled();
    await act(async () => mockReady());
    await fireEvent.press(shutter);
    expect(await screen.findByText(/exceeds 10 MB/)).toBeTruthy();
    expect(mockPersist).not.toHaveBeenCalled();
    await fireEvent.press(shutter);
    await waitFor(() => expect(mockPush).toHaveBeenCalledWith('/identify-applicant'));
    expect(mockTakePicture).toHaveBeenNthCalledWith(1, expect.objectContaining({ quality: 1 }));
    expect(mockTakePicture).toHaveBeenNthCalledWith(2, expect.objectContaining({ quality: 0.92 }));
    expect(mockPersist).toHaveBeenCalledWith('ok.jpg');
  });
});
