package expo.modules.camera;

import java.nio.ByteBuffer;
import java.util.Arrays;

/** Advisory preview measurements for the portrait TMC form. No image leaves the analyzer. */
public final class SheetQuality {
  private static final int W = 120, H = 160, STRIDE = W + 1;
  private final int[] integral = new int[STRIDE * (H + 1)];
  private final int[] texture = new int[W * H];
  private final int[] previous = new int[W * H];
  private final int[] light = new int[256];
  private final int[] row = new int[W * 4];
  private final int[] above = new int[W * 4];
  private final byte[] strokes = new byte[W * H * 16];
  private final int[] profile = new int[H * 4];
  private int stableFrames;
  private long lastTime;

  // CameraX YUV_420_888 has unit pixel stride in the Y plane, but rows may be padded.
  public String analyze(ByteBuffer y, int width, int height, int stride, long now) {
    boolean wide = width > height;
    int shortSide = Math.min(width, height), longSide = Math.max(width, height);
    if (shortSide < 320 || Math.abs(shortSide * 4 - longSide * 3) > longSide / 10) {
      return "unavailable";
    }
    Arrays.fill(light, 0);
    Arrays.fill(texture, 0);
    long fine = 0, coarse = 0;
    for (int j = 0; j < H * 4; j++) {
      int v = j * longSide / (H * 4);
      for (int i = 0; i < W * 4; i++) {
        int u = i * shortSide / (W * 4);
        int value = y.get(wide ? (shortSide - 1 - u) * stride + v : v * stride + u) & 255;
        row[i] = value;
        if (i >= 4 && j > 0) {
          strokes[j * W * 4 + i] = (byte)Math.min(100, Math.abs(value - row[i - 1]));
          int edge = Math.abs(value - row[i - 1]) + Math.abs(value - above[i]);
          texture[(j / 4) * W + i / 4] += Math.min(100, edge);
          if (i > 48 && i < 432 && j > 64 && j < 576) {
            light[value]++;
            fine += Math.abs(value - row[i - 1]);
            coarse += Math.abs(value - row[i - 4]);
          }
        }
        above[i] = value;
      }
    }
    long change = 0, total = 0;
    for (int j = 0; j < H; j++) {
      int sum = 0;
      for (int i = 0; i < W; i++) {
        int k = j * W + i;
        int energy = Math.min(40, texture[k] / 16);
        change += Math.abs(energy - previous[k]);
        previous[k] = energy;
        total += energy;
        sum += energy;
        integral[(j + 1) * STRIDE + i + 1] = integral[j * STRIDE + i + 1] + sum;
      }
    }
    boolean consecutive = lastTime != 0 && now - lastTime < 800;
    lastTime = now;
    int bright = 255, count = 0;
    while (bright > 0 && (count += light[bright]) < 19572) bright--;
    String issue;
    if (bright < 110) issue = "dark";
    else if (bright >= 252) issue = "glare";
    else if (fine < 430000 || fine < coarse * 0.46) issue = "focus";
    else if (consecutive && change > total * 0.48) issue = "motion";
    else issue = framing();
    if (issue != null || !consecutive) stableFrames = 0;
    if (issue != null) return issue;
    return ++stableFrames >= 3 ? "ready" : "checking";
  }

  private int sum(int x, int y, int w, int h) {
    int start = y * STRIDE + x, end = start + h * STRIDE;
    return integral[end + w] - integral[end] - integral[start + w] + integral[start];
  }

  // The template has three vertical blocks of bubbles, separated by unprinted
  // gutters. Fit their scale and offset independently near the top and bottom.
  private static final class Band {
    int left, width, score;
  }

  private Band fit(int top, boolean reversed) {
    Band best = new Band();
    for (int width = 64; width <= 134; width += 2) {
      int radius = width / 20;
      int a = Math.round(width * .135f), b = Math.round(width * .55f), c = Math.round(width * .81f);
      int gap = Math.round(width * .33f), gap2 = Math.round(width * .68f);
      for (int x = radius - a; x + c + radius <= W; x++) {
        int l = reversed ? W - x : x;
        int sign = reversed ? -1 : 1;
        int first = sum(l + sign * a - radius, top, radius * 2, 24);
        int mid = sum(l + sign * b - radius, top, radius * 2, 24);
        int last = sum(l + sign * c - radius, top, radius * 2, 24);
        int empty = sum(l + sign * gap - radius, top, radius * 2, 24)
                  + sum(l + sign * gap2 - radius, top, radius * 2, 24);
        int weakest = Math.min(first, Math.min(mid, last));
        int score = (first + mid + last + 3 * weakest - 3 * empty) / (radius * 2 * 24);
        if (score > best.score) {
          best.score = score;
          best.width = width;
          best.left = reversed ? l - width : l;
        }
      }
    }
    return best;
  }

  private String framing() {
    Band top = fit(46, false), bottom = fit(87, false);
    Band invertedTop = fit(46, true), invertedBottom = fit(87, true);
    boolean reversed = invertedTop.score + invertedBottom.score > top.score + bottom.score;
    if (reversed) {
      top = invertedTop;
      bottom = invertedBottom;
    }
    if (Math.min(top.score, bottom.score) < 28) return "align";
    if (Math.abs(top.width - bottom.width) > 8 ||
        Math.abs(top.left - bottom.left + (top.width - bottom.width) / 2) > 4) return "tilt";
    int width = (top.width + bottom.width) / 2;
    int left = (top.left + bottom.left) / 2;
    int height = Math.round(width * 3328f / 2404f);
    if (width < 96) return "closer";
    if (left < 2 || left + width > W - 2 || height > H - 4) return "edges";
    // Locate the header and footer relative to the fitted columns, even on a
    // white desk. These are estimates of page bounds, not detected paper edges.
    int best = 0, offset = 0;
    for (int y = -12; y <= H - height + 12; y++) {
      int header = y + Math.round(height * .14f);
      int footer = y + Math.round(height * .88f);
      if (reversed) {
        header = H - header;
        footer = H - footer;
      }
      if (Math.min(header, footer) < 5 || Math.max(header, footer) > H - 5) continue;
      int start = reversed ? left : left + width / 2;
      int score = Math.min(sum(left, header - 5, width, 10) / (width * 10),
                           sum(start, footer - 5, width / 2, 10) / (width / 2 * 10));
      if (score > best) {
        best = score;
        offset = y;
      }
    }
    if (best < 5) return "align";
    if (offset < 1 || offset + height >= H) return "edges";
    // Unlike the coarse frame fit, sample horizontal strokes at full preview
    // resolution. Require an unbroken run of printed rows in each TMC block.
    int origin = reversed ? W - left - width : left;
    if (!rowsVisible(origin, offset, width, height, reversed, .14, .19, 10)
        || !rowsVisible(origin, offset, width, height, reversed, .14, .414, 30)
        || !rowsVisible(origin, offset, width, height, reversed, .55, .192, 30)
        || !rowsVisible(origin, offset, width, height, reversed, .81, .191, 20)
        || !rowsVisible(origin, offset, width, height, reversed, .81, .602, 10)) {
      return "rows";
    }
    return null;
  }

  private boolean rowsVisible(int left, int top, int width, int height, boolean reversed,
                              double column, double first, int count) {
    int mid = (int)Math.round(4 * (left + column * width));
    int start = (int)Math.round(4 * (top + first * height));
    double pitch = 4 * height * 62.0 / 3328;
    int low = Math.max(1, start - 50);
    int high = Math.min(profile.length - 2, start + (int)(pitch * count) + 48);
    int total = 0;
    for (int y = low; y <= high; y++) {
      int sum = 0;
      for (int x = mid - 14; x < mid + 14; x++) {
        int pos = y * W * 4 + x;
        sum += strokes[reversed ? strokes.length - 1 - pos : pos];
      }
      profile[y] = sum / 28;
      total += profile[y];
    }
    // Bubble letters create a horizontal gradient peak, with a quiet gap
    // between adjacent rows. Follow the actual pitch to allow mild perspective.
    int threshold = Math.max(6, total / (high - low + 1));
    int run = 0, previousPeak = 0;
    for (int y = low; y <= high; y++) {
      if (profile[y] < threshold) continue;
      int begin = y;
      while (y < high && profile[y + 1] >= threshold) y++;
      if (y - begin < 2) continue;
      int peak = (begin + y) / 2;
      int gap = peak - previousPeak;
      if (gap < pitch * .65 || gap > pitch * 1.28) run = 0;
      if (run == 0 && peak > start + 12) return false;
      previousPeak = peak;
      // The printed section heading is itself a peak just before row one.
      if (++run == count + 1) return true;
    }
    return false;
  }
}
