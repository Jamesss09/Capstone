import { Ionicons } from '@expo/vector-icons';
import { CameraView, useCameraPermissions } from 'expo-camera';
import { File } from 'expo-file-system';
import { useIsFocused, useRouter } from 'expo-router';
import { useEffect, useRef, useState } from 'react';
import {
  ActivityIndicator,
  Linking,
  Pressable,
  StatusBar,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import type { CameraView as CameraViewInstance } from 'expo-camera';
import { SafeAreaView } from 'react-native-safe-area-context';

import { useScannerWorkflow } from '@/features/scanner/ScannerWorkflowContext';
import { persistAnswerSheetPhoto } from '@/features/scanner/answerSheetPhoto';
import { colors } from '@/theme/colors';

const hints = {
  checking: 'Checking quality… Hold steady with all four corners inside the frame.',
  unavailable: 'Live check unavailable. Fit all four corners and hold steady.',
  ready: 'Rows visible. Hold steady and tap the shutter.',
  rows: 'Rows unclear. Flatten the sheet, move closer and wait for focus.',
  dark: 'Too dark. Move to brighter, even lighting.',
  glare: 'Too bright. Move the sheet away from glare.',
  motion: 'Hold the phone steady above the sheet.',
  focus: 'Center the sheet and wait for focus.',
  align: 'Center the printed answer sheet inside the frame.',
  tilt: 'Keep the phone level and parallel to the sheet.',
  closer: 'Move closer. Keep all four corners in view.',
  edges: 'Move back slightly and center all four corners.',
};
type Quality = keyof typeof hints;

// Android places the full 4:3 sensor preview in the center in FIT mode.
// Matching the printed sheet to this guide covers ~79% of that image.
export function sheetGuide(width: number, height: number) {
  const previewWidth = Math.min(width, height * 3 / 4);
  const guideWidth = previewWidth * 0.875;
  const guideHeight = guideWidth * 3328 / 2404;
  return {
    width: guideWidth, height: guideHeight,
    left: (width - guideWidth) / 2, top: (height - guideHeight) / 2,
  };
}

export function CaptureScreen() {
  const isFocused = useIsFocused();
  return isFocused ? <ActiveCamera /> : null;
}

function ActiveCamera() {
  const router = useRouter();
  const { applicant, applicantDraft, setPhoto, setSource } = useScannerWorkflow();
  const cameraRef = useRef<CameraViewInstance>(null);
  const [permission, requestPermission] = useCameraPermissions();
  const [isCameraReady, setIsCameraReady] = useState(false);
  const [isCapturing, setIsCapturing] = useState(false);
  const [cameraError, setCameraError] = useState<string | null>(null);
  const [guide, setGuide] = useState<ReturnType<typeof sheetGuide> | null>(null);
  const [compact, setCompact] = useState(false);
  const [notice, setNotice] = useState('');
  const [quality, setQuality] = useState<Quality>('checking');
  const lastSample = useRef(0);
  const borderColor = quality === 'ready' ? '#4ADE80'
    : quality === 'checking' || quality === 'unavailable' ? colors.gold : '#FF6868';
  // Supplied by the Android prebuild plugin. Never leave a stale green frame.
  const liveCheck = {
    onSheetQuality: ({ nativeEvent }: { nativeEvent: { state: Quality } }) => {
      lastSample.current = Date.now();
      setQuality(nativeEvent.state);
    },
  };
  useEffect(() => {
    if (!isCameraReady) return;
    lastSample.current = Date.now();
    const timer = setInterval(() => {
      if (Date.now() - lastSample.current > 1800) setQuality('unavailable');
    }, 500);
    return () => clearInterval(timer);
  }, [isCameraReady]);

  const canRequestPermission = permission?.canAskAgain ?? true;
  const canCapture = Boolean(
    guide?.width &&
      permission?.granted &&
      isCameraReady &&
      !isCapturing &&
      !cameraError,
  );

  async function askForCameraPermission() {
    try {
      setCameraError(null);
      await requestPermission();
    } catch {
      setCameraError('Camera permission could not be requested. Please try again.');
    }
  }

  async function captureAnswerSheet() {
    if (!canCapture || cameraRef.current == null) {
      return;
    }

    setIsCapturing(true);
    setNotice('');

    try {
      const photo = await cameraRef.current.takePictureAsync({
        quality: compact ? 0.92 : 1,
        shutterSound: true,
      });

      if (!photo) {
        throw new Error('No photo was returned.');
      }

      if (new File(photo.uri).size > 10 * 1024 * 1024) {
        setNotice(compact
          ? 'Still over 10 MB. Go back and upload a smaller photo.'
          : 'Photo exceeds 10 MB. Tap the shutter again for a smaller file.');
        setCompact(true);
        return;
      }
      const persistedUri = await persistAnswerSheetPhoto(photo.uri, 'image/jpeg');
      if (!cameraRef.current) return;
      setSource('capture');
      setPhoto({ uri: persistedUri, mimeType: 'image/jpeg' });

      if (applicant || applicantDraft) {
        router.replace('/processing');
      } else {
        router.push('/identify-applicant');
      }
    } catch {
      setNotice('Photo could not be saved. Hold steady and try again.');
    } finally {
      setIsCapturing(false);
    }
  }

  function renderCameraContent() {
    if (permission == null) {
      return (
        <View style={styles.cameraMessage}>
          <ActivityIndicator color={colors.gold} />
          <Text style={styles.cameraMessageText}>Checking camera access…</Text>
        </View>
      );
    }

    if (!permission.granted) {
      return (
        <View style={styles.cameraMessage}>
          <Ionicons name="camera-outline" color={colors.gold} size={34} />
          <Text style={styles.cameraMessageTitle}>Camera access needed</Text>
          <Text style={styles.cameraMessageText}>
            Allow camera access to photograph the answer sheet.
          </Text>
          <Pressable
            onPress={
              canRequestPermission
                ? () => void askForCameraPermission()
                : () => void Linking.openSettings()
            }
            accessibilityRole="button"
            accessibilityLabel={canRequestPermission ? 'Allow Camera' : 'Open Settings'}
            style={({ pressed }) => [
              styles.permissionButton,
              pressed && styles.permissionButtonPressed,
            ]}
          >
            <Text style={styles.permissionButtonText}>
              {canRequestPermission ? 'Allow Camera' : 'Open Settings'}
            </Text>
          </Pressable>
        </View>
      );
    }

    if (cameraError) {
      return (
        <View style={styles.cameraMessage}>
          <Ionicons name="warning-outline" color={colors.gold} size={34} />
          <Text style={styles.cameraMessageTitle}>Camera unavailable</Text>
          <Text style={styles.cameraMessageText}>{cameraError}</Text>
        </View>
      );
    }

    return (
      <>
        <CameraView
          {...liveCheck}
          ref={cameraRef}
          style={StyleSheet.absoluteFill}
          facing="back"
          ratio="4:3"
          mode="picture"
          animateShutter={false}
          onCameraReady={() => setIsCameraReady(true)}
          onMountError={(error) => setCameraError(error.message)}
        />

        {guide && (
          <View pointerEvents="none" style={[StyleSheet.absoluteFill, styles.mask, {
            borderLeftWidth: guide.left, borderRightWidth: guide.left,
            borderTopWidth: guide.top, borderBottomWidth: guide.top,
          }]}>
            <View style={[styles.frameGuide, { borderColor }]}>
              <View style={[styles.guideCorner, styles.topLeftCorner, { borderColor }]} />
              <View style={[styles.guideCorner, styles.topRightCorner, { borderColor }]} />
              <View style={[styles.guideCorner, styles.bottomLeftCorner, { borderColor }]} />
              <View style={[styles.guideCorner, styles.bottomRightCorner, { borderColor }]} />
            </View>
          </View>
        )}
      </>
    );
  }

  return (
    <SafeAreaView style={styles.safeArea} edges={['top', 'right', 'bottom', 'left']}>
      <StatusBar barStyle="light-content" />
      <View style={styles.header}>
        <Pressable accessibilityRole="button" accessibilityLabel="Back to Scanner Home"
          onPress={() => router.back()} style={styles.back}>
          <Ionicons name="arrow-back" size={24} color={colors.surface} />
        </Pressable>
        <Text style={styles.title}>Scan Answer Sheet</Text>
        <Text style={styles.step}>Step 1 of 4</Text>
      </View>
      <View testID="camera-viewport" style={styles.cameraViewport} onLayout={({ nativeEvent: { layout } }) => {
        setGuide(sheetGuide(layout.width, layout.height));
      }}>
        {renderCameraContent()}
      </View>
      <View style={styles.controls}>
        <Text accessibilityLiveRegion="polite" style={[styles.hint, { color: notice ? colors.surface : borderColor }]}>
          {notice || hints[quality]}
        </Text>

        <Pressable
          onPress={() => void captureAnswerSheet()}
          accessibilityRole="button"
          accessibilityLabel="Capture answer sheet"
          accessibilityHint="Captures the answer sheet and continues the scan"
          disabled={!canCapture}
          style={({ pressed }) => [
            styles.shutterButton,
            !canCapture && styles.shutterButtonDisabled,
            pressed && canCapture && styles.shutterButtonPressed,
          ]}
        >
          {isCapturing ? (
            <ActivityIndicator color={colors.gold} size="small" />
          ) : (
            <View style={styles.shutterCenter} />
          )}
        </Pressable>
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safeArea: { flex: 1, backgroundColor: colors.navy },
  header: { flexDirection: 'row', alignItems: 'center', paddingRight: 16, minHeight: 52 },
  back: { width: 52, height: 52, alignItems: 'center', justifyContent: 'center' },
  title: { flex: 1, color: colors.surface, fontSize: 18, fontWeight: '700' },
  step: { color: colors.gold, fontSize: 12, fontWeight: '700' },
  cameraViewport: { flex: 1, overflow: 'hidden', backgroundColor: '#060D18' },
  controls: { alignItems: 'center', paddingHorizontal: 20, paddingVertical: 12, gap: 12 },
  hint: { minHeight: 38, fontSize: 14, lineHeight: 19, textAlign: 'center', maxWidth: 380 },
  cameraMessage: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 34,
  },
  cameraMessageTitle: {
    color: colors.surface,
    fontSize: 17,
    lineHeight: 23,
    fontWeight: '800',
    textAlign: 'center',
    marginTop: 10,
  },
  cameraMessageText: {
    color: '#D8DFEB',
    fontSize: 12,
    lineHeight: 18,
    textAlign: 'center',
    marginTop: 6,
  },
  permissionButton: {
    minHeight: 42,
    alignItems: 'center',
    justifyContent: 'center',
    borderRadius: 9,
    backgroundColor: colors.gold,
    paddingHorizontal: 18,
    marginTop: 16,
  },
  permissionButtonPressed: { opacity: 0.84 },
  permissionButtonText: { color: colors.navy, fontSize: 13, fontWeight: '800' },
  mask: { borderColor: 'rgba(4, 12, 25, 0.58)' },
  frameGuide: { flex: 1, borderWidth: 1, borderColor: colors.gold },
  guideCorner: {
    position: 'absolute',
    width: 30,
    height: 30,
    borderColor: colors.gold,
  },
  topLeftCorner: { top: -2, left: -2, borderTopWidth: 3, borderLeftWidth: 3 },
  topRightCorner: { top: -2, right: -2, borderTopWidth: 3, borderRightWidth: 3 },
  bottomLeftCorner: { bottom: -2, left: -2, borderBottomWidth: 3, borderLeftWidth: 3 },
  bottomRightCorner: { right: -2, bottom: -2, borderRightWidth: 3, borderBottomWidth: 3 },
  shutterButton: {
    width: 72,
    height: 72,
    alignSelf: 'center',
    alignItems: 'center',
    justifyContent: 'center',
    borderWidth: 4,
    borderColor: colors.gold,
    borderRadius: 36,
  },
  shutterButtonDisabled: { opacity: 0.42 },
  shutterButtonPressed: { transform: [{ scale: 0.95 }] },
  shutterCenter: { width: 54, height: 54, borderRadius: 27, backgroundColor: colors.surface },
});
