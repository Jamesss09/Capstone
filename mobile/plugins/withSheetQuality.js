const { withDangerousMod } = require('expo/config-plugins');
const fs = require('node:fs');
const path = require('node:path');

// Expo Camera 58 has no JS frame callback. Extend its existing CameraX session
// at Android prebuild, without a second camera or sending pixel buffers to JS.
function replaceOnce(source, anchor, replacement) {
  if (source.split(anchor).length !== 2) {
    throw new Error(`Review the Expo Camera integration: expected exactly one "${anchor}"`);
  }
  return source.replace(anchor, replacement);
}

module.exports = (config) => withDangerousMod(config, ['android', async (mod) => {
  const camera = path.dirname(require.resolve('expo-camera/package.json'));
  const dir = path.join(camera, 'android/src/main/java/expo/modules/camera');
  const modulePath = path.join(dir, 'CameraViewModule.kt');
  const viewPath = path.join(dir, 'ExpoCameraView.kt');
  const events = fs.readFileSync(modulePath, 'utf8');
  const view = fs.readFileSync(viewPath, 'utf8');
  if (!view.includes('private val onSheetQuality by')) {
    let next = replaceOnce(view, 'import kotlinx.coroutines.launch',
      'import kotlinx.coroutines.launch\nimport kotlinx.coroutines.asExecutor');
    next = replaceOnce(next, 'private val onCameraReady by', `private val onSheetQuality by EventDispatcher<Map<String, Any>>()
  private val onCameraReady by`);
    next = replaceOnce(next, 'val imageCaptureBuilder = ImageCapture.Builder()',
      `val imageCaptureBuilder = ImageCapture.Builder()
      .setCaptureMode(ImageCapture.CAPTURE_MODE_MAXIMIZE_QUALITY)`);
    next = replaceOnce(next, 'imageAnalysisUseCase = if (shouldScanBarcodes) {',
      `imageAnalysisUseCase = if (!shouldScanBarcodes && cameraMode == CameraMode.PICTURE) {
      createSheetAnalyzer()
    } else if (shouldScanBarcodes) {`);
    next = replaceOnce(next, 'camera = cameraProvider.bindToLifecycle(currentActivity, cameraSelector, useCases)',
      `camera = try {
      cameraProvider.bindToLifecycle(currentActivity, cameraSelector, useCases)
    } catch (error: IllegalArgumentException) {
      // Some older cameras cannot bind a third stream at still-photo resolution.
      if (shouldScanBarcodes || imageAnalysisUseCase == null) throw error
      releaseBarcodeAnalyzer()
      imageAnalysisUseCase = null
      cameraProvider.unbindAll()
      onSheetQuality(mapOf("state" to "unavailable"))
      cameraProvider.bindToLifecycle(currentActivity, cameraSelector, preview, requireNotNull(imageCaptureUseCase))
    }`);
    next = replaceOnce(next, 'private fun createImageAnalyzer()', `private fun createSheetAnalyzer(): ImageAnalysis {
    val quality = SheetQuality()
    var lastSample = -1000L
    val stream = ImageAnalysis.Builder()
      .setResolutionSelector(ResolutionSelector.Builder()
        .setResolutionStrategy(ResolutionStrategy(Size(640, 480),
          ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER))
        .build())
      .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
      .build()
    stream.setAnalyzer(Dispatchers.Default.asExecutor()) { frame ->
      try {
        val now = android.os.SystemClock.elapsedRealtime()
        if (now - lastSample >= 220) {
          lastSample = now
          val plane = frame.planes[0]
          val state = quality.analyze(plane.buffer.slice(), frame.width, frame.height, plane.rowStride, now)
          post {
            if (imageAnalysisUseCase === stream && isAttachedToWindow) {
              onSheetQuality(mapOf("state" to state))
            }
          }
        }
      } catch (e: RuntimeException) {
        Log.w(CameraViewModule.TAG, "Preview analysis unavailable", e)
        stream.clearAnalyzer()
        post { if (imageAnalysisUseCase === stream) onSheetQuality(mapOf("state" to "unavailable")) }
      } finally {
        frame.close()
      }
    }
    return stream
  }

  private fun createImageAnalyzer()`);
    fs.writeFileSync(viewPath, next);
  }
  if (!events.includes('"onSheetQuality"')) {
    fs.writeFileSync(modulePath, replaceOnce(events, '"onCameraReady",', '"onCameraReady",\n  "onSheetQuality",'));
  }
  fs.copyFileSync(path.join(__dirname, 'SheetQuality.java'), path.join(dir, 'SheetQuality.java'));
  return mod;
}]);
