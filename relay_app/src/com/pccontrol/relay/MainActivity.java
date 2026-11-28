package com.pccontrol.relay;

import android.Manifest;
import android.animation.ValueAnimator;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.ColorFilter;
import android.graphics.Paint;
import android.graphics.PixelFormat;
import android.graphics.RadialGradient;
import android.graphics.Rect;
import android.graphics.Shader;
import android.graphics.Typeface;
import android.graphics.drawable.ColorDrawable;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.Settings;
import android.text.InputType;
import android.text.TextUtils;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.animation.DecelerateInterpolator;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

/**
 * PcControl Ретранслятор — native Android UI built 1:1 on the PC Control mobile design system
 * (OLED #030303 + radial crimson glow, #121212 18dp cards, #1D1D1D inner surfaces, #FF0033 brand
 * accent, emerald WOL start gradient, soft crimson danger stop button, tactile press scaling):
 *   1. First-run mandatory background-survival setup modal (Battery, Notifications, OEM autostart).
 *   2. Prominent Start / Stop Relay hero card + Test Wake PC button.
 *   3. Mandatory background-survival checklist card (Battery, Notifications, Boot autostart, OEM).
 *   4. Tailscale VPN & Home Wi-Fi addresses with one-tap Copy pills.
 *   5. Pre-filled collapsible PC configuration (MAC, Port, LAN IP, optional Token).
 *   6. Live incoming wake request journal.
 */
public final class MainActivity extends Activity {

    private static final int REQ_NOTIF = 101;

    // Exact PC Control mobile design tokens (matching PcViews.java / styles.css)
    private static final int BG = 0xFF030303;
    private static final int SURFACE = 0xFF121212;
    private static final int SURFACE2 = 0xFF1D1D1D;
    private static final int SURFACE3 = 0xFF282828;
    private static final int BORDER = 0x12FFFFFF;          // rgba(255,255,255,0.07)
    private static final int BORDER_STRONG = 0x21FFFFFF;   // rgba(255,255,255,0.13)
    private static final int TEXT = 0xFFFFFFFF;
    private static final int SUBTEXT = 0xFFAAAAAA;
    private static final int MUTED = 0xFF717171;
    private static final int RED = 0xFFFF0033;
    private static final int RED_SOFT = 0x14FF0033;
    private static final int RED_BORDER = 0x59FF0033;
    private static final int DANGER = 0xFFFF453A;
    private static final int DANGER_BG = 0x21FF453A;
    private static final int DANGER_BORDER = 0x40FF453A;
    private static final int GREEN = 0xFF22C55E;
    private static final int GREEN_TEXT = 0xFF4ADE80;
    private static final int EMERALD_DOT = 0xFF00E676;
    private static final int AMBER = 0xFFF59E0B;

    // Custom pressable button styles (matching PcViews.Btn)
    private static final int ST_WOL = 1;
    private static final int ST_DANGER = 2;
    private static final int ST_RED = 3;
    private static final int ST_RED_SOFT = 4;
    private static final int ST_SEC = 5;

    private Typeface mediumFace;
    private RelayConfig config;

    private View statusDot;
    private TextView statusPillText;
    private ValueAnimator statusPulse;

    private PillBtn btnToggleRelay;
    private PillBtn btnTestWake;
    private TextView txtHeroHint;

    private TextView badgeBattery;
    private PillBtn btnBattery;
    private TextView badgeNotif;
    private PillBtn btnNotif;
    private CheckBox chkAutostart;
    private TextView txtWifiUrl;
    private TextView txtTsUrl;
    private PillBtn btnCopyWifi;
    private PillBtn btnCopyTs;

    private EditText edtMac;
    private EditText edtPort;
    private EditText edtPcLan;
    private EditText edtToken;
    private CheckBox chkRequireToken;
    private TextView txtCfgSummary;
    private TextView txtLog;
    private LinearLayout cfgFieldsWrap;
    private PillBtn btnToggleCfg;

    private AlertDialog setupDialog;
    private TextView dlgBatStatus;
    private TextView dlgNotifStatus;
    private PillBtn dlgBatBtn;
    private PillBtn dlgNotifBtn;
    private boolean setupPromptDismissed = false;

    private String detectedWifiUrl = "";
    private String detectedTsUrl = "";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        requestWindowFeature(Window.FEATURE_NO_TITLE);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            getWindow().setStatusBarColor(BG);
            getWindow().setNavigationBarColor(BG);
        }

        config = RelayConfig.load(this);
        setContentView(buildUi());
        RelayState.setListener(() -> runOnUiThread(this::refreshUi));
        refreshUi();
        maybeShowMandatorySetupDialog();
    }

    @Override
    protected void onResume() {
        super.onResume();
        refreshUi();
        updateSetupDialogState();
    }

    @Override
    protected void onDestroy() {
        RelayState.setListener(null);
        stopStatusPulse();
        if (setupDialog != null && setupDialog.isShowing()) {
            try { setupDialog.dismiss(); } catch (Exception ignored) {}
        }
        super.onDestroy();
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        refreshUi();
        updateSetupDialogState();
    }

    // ---- Design System Primitives (1:1 with PcViews.java) ----

    private int dp(float v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    private Typeface face(int weight) {
        if (weight >= 600) return Typeface.DEFAULT_BOLD;
        if (weight >= 500) {
            if (mediumFace == null) mediumFace = Typeface.create("sans-serif-medium", Typeface.NORMAL);
            return mediumFace;
        }
        return Typeface.DEFAULT;
    }

    private GradientDrawable rect(int fill, float radiusDp, int stroke, float strokeDp) {
        GradientDrawable g = new GradientDrawable();
        g.setColor(fill);
        g.setCornerRadius(dp(radiusDp));
        if (strokeDp > 0 && stroke != 0) g.setStroke(Math.max(1, dp(strokeDp)), stroke);
        return g;
    }

    private GradientDrawable pill(int fill, int stroke) {
        GradientDrawable g = new GradientDrawable();
        g.setColor(fill);
        g.setCornerRadius(dp(999));
        if (stroke != 0) g.setStroke(Math.max(1, dp(1)), stroke);
        return g;
    }

    private GradientDrawable oval(int fill) {
        GradientDrawable g = new GradientDrawable();
        g.setShape(GradientDrawable.OVAL);
        g.setColor(fill);
        return g;
    }

    private GradientDrawable gradient(int[] colors, float radiusDp, int stroke) {
        GradientDrawable g = new GradientDrawable(GradientDrawable.Orientation.TL_BR, colors);
        g.setCornerRadius(dp(radiusDp));
        if (stroke != 0) g.setStroke(Math.max(1, dp(1)), stroke);
        return g;
    }

    private void pressable(View v) {
        v.setOnTouchListener((view, ev) -> {
            if (!view.isEnabled()) return false;
            switch (ev.getActionMasked()) {
                case MotionEvent.ACTION_DOWN:
                    view.animate().scaleX(0.97f).scaleY(0.97f).setDuration(95)
                            .setInterpolator(new DecelerateInterpolator()).start();
                    break;
                case MotionEvent.ACTION_UP:
                case MotionEvent.ACTION_CANCEL:
                    view.animate().scaleX(1f).scaleY(1f).setDuration(140)
                            .setInterpolator(new DecelerateInterpolator()).start();
                    break;
                default:
                    break;
            }
            return false;
        });
    }

    private TextView text(CharSequence s, float sp, int color, int weight) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(TypedValue.COMPLEX_UNIT_SP, sp);
        t.setTextColor(color);
        t.setTypeface(face(weight));
        t.setIncludeFontPadding(false);
        t.setLineSpacing(0, 1.18f);
        return t;
    }

    private TextView cardTitle(String s) {
        TextView t = text(s.toUpperCase(), 11.5f, MUTED, 600);
        t.setLetterSpacing(0.06f);
        LinearLayout.LayoutParams lp = matchWrap();
        lp.leftMargin = dp(2);
        lp.bottomMargin = dp(12);
        t.setLayoutParams(lp);
        return t;
    }

    private LinearLayout.LayoutParams matchWrap() {
        return new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
    }

    private LinearLayout.LayoutParams wrap() {
        return new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
    }

    private LinearLayout.LayoutParams weight(float w) {
        return new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, w);
    }

    private LinearLayout card() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setBackground(rect(SURFACE, 18, BORDER, 1));
        int p = dp(16);
        box.setPadding(p, p, p, p);
        LinearLayout.LayoutParams lp = matchWrap();
        lp.bottomMargin = dp(12);
        box.setLayoutParams(lp);
        return box;
    }

    private EditText makeInput(String hint, String value, int inputType) {
        EditText et = new EditText(this);
        et.setHint(hint);
        et.setHintTextColor(MUTED);
        et.setText(value);
        et.setTextColor(TEXT);
        et.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13.5f);
        et.setTypeface(Typeface.MONOSPACE);
        et.setInputType(inputType);
        et.setSingleLine(true);
        et.setBackground(rect(SURFACE2, 12, BORDER_STRONG, 1));
        et.setPadding(dp(13), dp(11), dp(13), dp(11));
        LinearLayout.LayoutParams lp = matchWrap();
        lp.topMargin = dp(5);
        lp.bottomMargin = dp(11);
        et.setLayoutParams(lp);
        return et;
    }

    private void tintCheckBox(CheckBox cb) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            cb.setButtonTintList(new ColorStateList(
                    new int[][]{{android.R.attr.state_checked}, {}},
                    new int[]{RED, SUBTEXT}
            ));
        }
    }

    /** OLED #030303 background with radial crimson glow at 50% -10% (identical to PcViews.BodyBackground). */
    private static final class BodyBackground extends Drawable {
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);

        @Override
        protected void onBoundsChange(Rect b) {
            float cx = b.width() / 2f;
            float cy = -0.1f * b.height();
            float far = (float) Math.hypot(Math.max(cx, b.width() - cx), b.height() - cy);
            float r = Math.max(1f, far * 0.55f);
            paint.setShader(new RadialGradient(cx, cy, r, 0x16FF0033, 0x00030303, Shader.TileMode.CLAMP));
        }

        @Override
        public void draw(Canvas canvas) {
            canvas.drawColor(BG);
            canvas.drawRect(getBounds(), paint);
        }

        @Override public void setAlpha(int alpha) {}
        @Override public void setColorFilter(ColorFilter cf) {}
        @Override public int getOpacity() { return PixelFormat.OPAQUE; }
    }

    /** Centered max-480dp column so Relay looks balanced on phones, foldables & tablets. */
    private final class CenterColumn extends FrameLayout {
        CenterColumn(Context c) { super(c); }

        @Override
        protected void onMeasure(int wSpec, int hSpec) {
            int maxW = dp(480);
            int padH = dp(14);
            int avail = MeasureSpec.getSize(wSpec) - padH * 2;
            int childW = Math.min(Math.max(0, avail), maxW);
            super.onMeasure(wSpec, hSpec);
            if (getChildCount() > 0) {
                View child = getChildAt(0);
                child.measure(
                        MeasureSpec.makeMeasureSpec(childW, MeasureSpec.EXACTLY),
                        MeasureSpec.makeMeasureSpec(0, MeasureSpec.UNSPECIFIED)
                );
                setMeasuredDimension(
                        MeasureSpec.getSize(wSpec),
                        child.getMeasuredHeight() + getPaddingTop() + getPaddingBottom()
                );
            }
        }

        @Override
        protected void onLayout(boolean changed, int l, int t, int r, int b) {
            if (getChildCount() == 0) return;
            View child = getChildAt(0);
            int cw = child.getMeasuredWidth();
            int left = ((r - l) - cw) / 2;
            child.layout(left, getPaddingTop(), left + cw, getPaddingTop() + child.getMeasuredHeight());
        }
    }

    /** Custom tactile pressable button matching PcViews.Btn. */
    private final class PillBtn extends LinearLayout {
        final TextView label;
        View dot;
        private int currentStyle = -1;
        private float radiusDp = 12f;

        PillBtn(CharSequence textVal, int style, float textSp, float hPadDp, float vPadDp, float minHDp) {
            super(MainActivity.this);
            setOrientation(HORIZONTAL);
            setGravity(Gravity.CENTER);
            setPadding(dp(hPadDp), dp(vPadDp), dp(hPadDp), dp(vPadDp));
            if (minHDp > 0) setMinimumHeight(dp(minHDp));
            label = text(textVal, textSp, TEXT, 600);
            label.setGravity(Gravity.CENTER);
            label.setMaxLines(2);
            label.setEllipsize(TextUtils.TruncateAt.END);
            addView(label, wrap());
            setClickable(true);
            setFocusable(true);
            pressable(this);
            setStyle(style);
        }

        PillBtn withDot() {
            dot = new View(MainActivity.this);
            dot.setBackground(oval(MUTED));
            LayoutParams p = new LayoutParams(dp(9), dp(9));
            p.rightMargin = dp(9);
            addView(dot, 0, p);
            return this;
        }

        PillBtn radius(float r) {
            radiusDp = r;
            int s = currentStyle;
            currentStyle = -1;
            setStyle(s);
            return this;
        }

        void setText(CharSequence s) {
            label.setText(s);
        }

        void setStyle(int st) {
            if (st == currentStyle) return;
            currentStyle = st;
            switch (st) {
                case ST_WOL:
                    setBackground(gradient(new int[]{0x2E22C55E, 0x1410B981}, radiusDp, 0x7322C55E));
                    label.setTextColor(GREEN_TEXT);
                    label.setTypeface(face(600));
                    if (dot != null) dot.setBackground(oval(EMERALD_DOT));
                    break;
                case ST_DANGER:
                    setBackground(rect(DANGER_BG, radiusDp, DANGER_BORDER, 1));
                    label.setTextColor(DANGER);
                    label.setTypeface(face(600));
                    if (dot != null) dot.setBackground(oval(DANGER));
                    break;
                case ST_RED:
                    setBackground(rect(RED, radiusDp, 0, 0));
                    label.setTextColor(TEXT);
                    label.setTypeface(face(600));
                    if (dot != null) dot.setBackground(oval(TEXT));
                    break;
                case ST_RED_SOFT:
                    setBackground(rect(RED_SOFT, radiusDp, RED_BORDER, 1));
                    label.setTextColor(0xFFFF6B81);
                    label.setTypeface(face(600));
                    if (dot != null) dot.setBackground(oval(RED));
                    break;
                default:
                    setBackground(rect(SURFACE2, radiusDp, BORDER_STRONG, 1));
                    label.setTextColor(TEXT);
                    label.setTypeface(face(500));
                    if (dot != null) dot.setBackground(oval(MUTED));
                    break;
            }
        }

        @Override
        public void setEnabled(boolean enabled) {
            super.setEnabled(enabled);
            setAlpha(enabled ? 1f : 0.42f);
        }
    }

    private FrameLayout buildLogoFrame(int sizeDp, float cornerDp) {
        FrameLayout icon = new FrameLayout(this);
        icon.setBackground(rect(0xFF000000, cornerDp, 0x66FF0033, 1));
        icon.setClipToOutline(true);
        icon.setElevation(dp(5));
        if (Build.VERSION.SDK_INT >= 28) {
            icon.setOutlineSpotShadowColor(RED);
            icon.setOutlineAmbientShadowColor(RED);
        }
        ImageView logo = new ImageView(this);
        logo.setImageResource(R.drawable.pc_logo);
        logo.setScaleType(ImageView.ScaleType.CENTER_CROP);
        icon.addView(logo, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        icon.setLayoutParams(new LinearLayout.LayoutParams(dp(sizeDp), dp(sizeDp)));
        return icon;
    }

    // ---- Mandatory First-Run Background Setup Modal (matching PcModal) ----

    private void maybeShowMandatorySetupDialog() {
        if (setupPromptDismissed) return;
        if (isBatteryOptimizationIgnored() && hasNotificationPermission()) return;
        if (setupDialog != null && setupDialog.isShowing()) {
            updateSetupDialogState();
            return;
        }

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setBackground(rect(SURFACE, 20, BORDER_STRONG, 1));
        box.setPadding(dp(20), dp(18), dp(20), dp(18));

        // Modal header with authentic PC Control logo
        LinearLayout mh = new LinearLayout(this);
        mh.setOrientation(LinearLayout.HORIZONTAL);
        mh.setGravity(Gravity.CENTER_VERTICAL);
        mh.addView(buildLogoFrame(34, 9));
        LinearLayout mt = new LinearLayout(this);
        mt.setOrientation(LinearLayout.VERTICAL);
        mt.addView(text("Обязательная настройка фона", 16f, TEXT, 700));
        mt.addView(text("PcControl Ретранслятор", 11.5f, MUTED, 500));
        LinearLayout.LayoutParams mtp = weight(1f);
        mtp.leftMargin = dp(11);
        mh.addView(mt, mtp);
        box.addView(mh, matchWrap());

        TextView intro = text(
                "Чтобы Android не выгружал ретранслятор при выключенном экране, включите эти параметры сейчас:",
                12.5f, SUBTEXT, 400);
        intro.setPadding(0, dp(12), 0, dp(14));
        box.addView(intro);

        dlgBatStatus = text("", 12.5f, AMBER, 600);
        box.addView(dlgBatStatus);
        dlgBatBtn = new PillBtn("1. Отключить ограничения батареи", ST_RED, 13f, 14, 11, 44).radius(12);
        dlgBatBtn.setOnClickListener(v -> requestBatteryOptimizationExemption());
        LinearLayout.LayoutParams b1 = matchWrap();
        b1.topMargin = dp(6);
        b1.bottomMargin = dp(12);
        box.addView(dlgBatBtn, b1);

        dlgNotifStatus = text("", 12.5f, AMBER, 600);
        box.addView(dlgNotifStatus);
        dlgNotifBtn = new PillBtn("2. Разрешить уведомления службы", ST_RED_SOFT, 13f, 14, 11, 44).radius(12);
        dlgNotifBtn.setOnClickListener(v -> requestNotificationPermission());
        LinearLayout.LayoutParams b2 = matchWrap();
        b2.topMargin = dp(6);
        b2.bottomMargin = dp(12);
        box.addView(dlgNotifBtn, b2);

        PillBtn oemBtn = new PillBtn("3. Автозапуск и фон (Xiaomi / Samsung / др.)", ST_SEC, 12.5f, 14, 11, 42).radius(12);
        oemBtn.setOnClickListener(v -> openOemBackgroundSettings());
        LinearLayout.LayoutParams b3 = matchWrap();
        b3.bottomMargin = dp(14);
        box.addView(oemBtn, b3);

        PillBtn doneBtn = new PillBtn("Готово — перейти к запуску", ST_WOL, 13.5f, 14, 12, 46).radius(14);
        doneBtn.setOnClickListener(v -> {
            setupPromptDismissed = true;
            if (setupDialog != null) setupDialog.dismiss();
        });
        box.addView(doneBtn, matchWrap());

        setupDialog = new AlertDialog.Builder(this)
                .setView(box)
                .setCancelable(true)
                .setOnCancelListener(d -> setupPromptDismissed = true)
                .create();
        setupDialog.show();
        if (setupDialog.getWindow() != null) {
            setupDialog.getWindow().setBackgroundDrawable(new ColorDrawable(Color.TRANSPARENT));
        }
        updateSetupDialogState();
    }

    private void updateSetupDialogState() {
        if (setupDialog == null || !setupDialog.isShowing()) return;
        boolean batOk = isBatteryOptimizationIgnored();
        boolean notifOk = hasNotificationPermission();
        if (dlgBatStatus != null) {
            dlgBatStatus.setText(batOk ? "✓ 1. Батарея: без ограничений" : "• 1. Батарея: ограничения ещё включены");
            dlgBatStatus.setTextColor(batOk ? GREEN_TEXT : AMBER);
        }
        if (dlgBatBtn != null) dlgBatBtn.setVisibility(batOk ? View.GONE : View.VISIBLE);
        if (dlgNotifStatus != null) {
            dlgNotifStatus.setText(notifOk ? "✓ 2. Уведомления: разрешены" : "• 2. Уведомления: нужно разрешить");
            dlgNotifStatus.setTextColor(notifOk ? GREEN_TEXT : AMBER);
        }
        if (dlgNotifBtn != null) dlgNotifBtn.setVisibility(notifOk ? View.GONE : View.VISIBLE);
        if (batOk && notifOk) {
            setupPromptDismissed = true;
            setupDialog.dismiss();
            Toast.makeText(this, "Готово! Все обязательные настройки фона включены.", Toast.LENGTH_SHORT).show();
        }
    }

    // ---- Main UI (matching PC Control MainActivity + PcViews) ----

    private View buildUi() {
        ScrollView scroll = new ScrollView(this);
        scroll.setBackground(new BodyBackground());
        scroll.setFillViewport(true);
        scroll.setOverScrollMode(View.OVER_SCROLL_IF_CONTENT_SCROLLS);

        CenterColumn cc = new CenterColumn(this);
        cc.setPadding(0, dp(16), 0, dp(40));

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        cc.addView(root);
        scroll.addView(cc, new ScrollView.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // 1. Authentic PC Control Header (logo frame + title/subtitle + pulsing status pill)
        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setGravity(Gravity.CENTER_VERTICAL);
        header.setPadding(dp(2), dp(2), dp(2), dp(14));

        header.addView(buildLogoFrame(36, 9));

        LinearLayout brandCol = new LinearLayout(this);
        brandCol.setOrientation(LinearLayout.VERTICAL);
        TextView title = text("PcControl", 17.5f, TEXT, 700);
        title.setLetterSpacing(-0.02f);
        brandCol.addView(title);
        String subText = config.pcName.isEmpty()
                ? "Ретранслятор Wake-on-LAN"
                : "Ретранслятор · " + config.pcName;
        TextView sub = text(subText, 11f, MUTED, 500);
        sub.setSingleLine(true);
        sub.setEllipsize(TextUtils.TruncateAt.END);
        sub.setPadding(0, dp(2), 0, 0);
        brandCol.addView(sub);
        LinearLayout.LayoutParams bp = weight(1f);
        bp.leftMargin = dp(10);
        bp.rightMargin = dp(8);
        header.addView(brandCol, bp);

        LinearLayout pillBox = new LinearLayout(this);
        pillBox.setOrientation(LinearLayout.HORIZONTAL);
        pillBox.setGravity(Gravity.CENTER_VERTICAL);
        pillBox.setBackground(pill(SURFACE2, BORDER_STRONG));
        pillBox.setPadding(dp(11), dp(6), dp(11), dp(6));
        statusDot = new View(this);
        statusDot.setBackground(oval(MUTED));
        pillBox.addView(statusDot, new LinearLayout.LayoutParams(dp(7), dp(7)));
        statusPillText = text("ОСТАНОВЛЕН", 11.5f, SUBTEXT, 600);
        statusPillText.setSingleLine(true);
        LinearLayout.LayoutParams stp = wrap();
        stp.leftMargin = dp(7);
        pillBox.addView(statusPillText, stp);
        header.addView(pillBox, wrap());

        root.addView(header, matchWrap());

        // 2. Hero Relay Control Card
        LinearLayout hero = card();
        hero.addView(cardTitle("Управление ретранслятором"));

        btnToggleRelay = new PillBtn("ЗАПУСТИТЬ РЕТРАНСЛЯТОР", ST_WOL, 14.5f, 16, 14, 52)
                .withDot()
                .radius(14);
        btnToggleRelay.setOnClickListener(v -> toggleRelay());
        hero.addView(btnToggleRelay, matchWrap());

        txtHeroHint = text("", 12f, SUBTEXT, 400);
        txtHeroHint.setPadding(dp(2), dp(10), dp(2), dp(12));
        hero.addView(txtHeroHint);

        btnTestWake = new PillBtn("Проверить включение ПК (Wake-on-LAN)", ST_SEC, 13f, 14, 11, 44).radius(12);
        btnTestWake.setOnClickListener(v -> triggerTestWake());
        hero.addView(btnTestWake, matchWrap());

        root.addView(hero);

        // 3. Mandatory Background-Survival Checklist Card
        LinearLayout checkCard = card();
        checkCard.addView(cardTitle("Обязательные настройки фона"));
        TextView chkDesc = text(
                "Отключите ограничения батареи и разрешите автозапуск — тогда Android не закроет службу в фоне.",
                12f, SUBTEXT, 400);
        chkDesc.setPadding(dp(2), 0, dp(2), dp(12));
        checkCard.addView(chkDesc);

        // Row 1: Battery Optimization
        LinearLayout rowBat = makeInnerRow("1. Батарея без ограничений");
        badgeBattery = (TextView) rowBat.getTag();
        btnBattery = new PillBtn("Разрешить", ST_RED, 12f, 12, 8, 34).radius(10);
        btnBattery.setOnClickListener(v -> requestBatteryOptimizationExemption());
        rowBat.addView(btnBattery, wrap());
        checkCard.addView(rowBat);

        // Row 2: Notifications (Android 13+)
        LinearLayout rowNotif = makeInnerRow("2. Уведомления службы");
        badgeNotif = (TextView) rowNotif.getTag();
        btnNotif = new PillBtn("Включить", ST_RED_SOFT, 12f, 12, 8, 34).radius(10);
        btnNotif.setOnClickListener(v -> requestNotificationPermission());
        rowNotif.addView(btnNotif, wrap());
        checkCard.addView(rowNotif);

        // Row 3: Boot autostart
        LinearLayout rowAuto = new LinearLayout(this);
        rowAuto.setOrientation(LinearLayout.HORIZONTAL);
        rowAuto.setGravity(Gravity.CENTER_VERTICAL);
        rowAuto.setBackground(rect(SURFACE2, 14, BORDER, 1));
        rowAuto.setPadding(dp(10), dp(8), dp(12), dp(8));
        LinearLayout.LayoutParams alp = matchWrap();
        alp.bottomMargin = dp(10);
        rowAuto.setLayoutParams(alp);

        chkAutostart = new CheckBox(this);
        chkAutostart.setText("3. Автозапуск при включении телефона");
        chkAutostart.setTextColor(TEXT);
        chkAutostart.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f);
        chkAutostart.setTypeface(face(500));
        chkAutostart.setChecked(config.autostartOnBoot);
        tintCheckBox(chkAutostart);
        chkAutostart.setOnCheckedChangeListener((b, checked) -> {
            config.autostartOnBoot = checked;
            config.save(this);
        });
        rowAuto.addView(chkAutostart, weight(1f));
        checkCard.addView(rowAuto);

        PillBtn btnOem = new PillBtn("Настройки автозапуска и фона (Xiaomi / Samsung / др.)", ST_SEC, 12.5f, 12, 11, 42).radius(12);
        btnOem.setOnClickListener(v -> openOemBackgroundSettings());
        checkCard.addView(btnOem, matchWrap());

        root.addView(checkCard);

        // 4. Addresses Card (Tailscale VPN + Home Wi-Fi)
        LinearLayout netCard = card();
        netCard.addView(cardTitle("Адреса этого ретранслятора"));
        TextView netSub = text(
                "Скопируйте Tailscale-адрес и впишите в PC Control на основном телефоне (Настройки → Сервер → Ретранслятор WOL).",
                12f, SUBTEXT, 400);
        netSub.setPadding(dp(2), 0, dp(2), dp(12));
        netCard.addView(netSub);

        LinearLayout tsRow = makeAddressRow("TAILSCALE VPN", "—");
        txtTsUrl = (TextView) tsRow.getTag();
        btnCopyTs = new PillBtn("Копировать", ST_RED_SOFT, 11.5f, 11, 8, 34).radius(10);
        btnCopyTs.setOnClickListener(v -> copyToClipboard(detectedTsUrl, "Tailscale URL"));
        tsRow.addView(btnCopyTs, wrap());
        netCard.addView(tsRow);

        LinearLayout wifiRow = makeAddressRow("ДОМАШНИЙ WI-FI", "—");
        txtWifiUrl = (TextView) wifiRow.getTag();
        btnCopyWifi = new PillBtn("Копировать", ST_SEC, 11.5f, 11, 8, 34).radius(10);
        btnCopyWifi.setOnClickListener(v -> copyToClipboard(detectedWifiUrl, "Wi-Fi URL"));
        wifiRow.addView(btnCopyWifi, wrap());
        netCard.addView(wifiRow);

        PillBtn btnRefreshNet = new PillBtn("Обновить адреса сети", ST_SEC, 12.5f, 12, 10, 40).radius(12);
        btnRefreshNet.setOnClickListener(v -> refreshUi());
        LinearLayout.LayoutParams rlp = matchWrap();
        rlp.topMargin = dp(4);
        netCard.addView(btnRefreshNet, rlp);

        root.addView(netCard);

        // 5. PC Settings Card (pre-filled at APK build time; collapsed when MAC is already embedded)
        LinearLayout cfgCard = card();
        LinearLayout cfgHead = new LinearLayout(this);
        cfgHead.setOrientation(LinearLayout.HORIZONTAL);
        cfgHead.setGravity(Gravity.CENTER_VERTICAL);

        LinearLayout cfgTitles = new LinearLayout(this);
        cfgTitles.setOrientation(LinearLayout.VERTICAL);
        TextView cfgTitle = text("НАСТРОЙКИ ПК", 11.5f, MUTED, 600);
        cfgTitle.setLetterSpacing(0.06f);
        cfgTitles.addView(cfgTitle);
        txtCfgSummary = text(
                config.mac.isEmpty() ? "Укажите MAC-адрес ПК" : ("MAC: " + config.mac + " · :" + config.port),
                12.5f, SUBTEXT, 500);
        txtCfgSummary.setTypeface(Typeface.MONOSPACE);
        txtCfgSummary.setPadding(0, dp(4), 0, 0);
        cfgTitles.addView(txtCfgSummary);
        cfgHead.addView(cfgTitles, weight(1f));

        btnToggleCfg = new PillBtn(config.mac.isEmpty() ? "Скрыть" : "Изменить", ST_SEC, 12f, 12, 8, 34).radius(10);
        cfgHead.addView(btnToggleCfg, wrap());
        cfgCard.addView(cfgHead, matchWrap());

        cfgFieldsWrap = new LinearLayout(this);
        cfgFieldsWrap.setOrientation(LinearLayout.VERTICAL);
        cfgFieldsWrap.setPadding(0, dp(14), 0, 0);
        cfgFieldsWrap.setVisibility(config.mac.isEmpty() ? View.VISIBLE : View.GONE);
        btnToggleCfg.setOnClickListener(v -> {
            boolean show = cfgFieldsWrap.getVisibility() != View.VISIBLE;
            cfgFieldsWrap.setVisibility(show ? View.VISIBLE : View.GONE);
            btnToggleCfg.setText(show ? "Скрыть" : "Изменить");
        });

        cfgFieldsWrap.addView(text("MAC-АДРЕС ПК", 11f, MUTED, 600));
        edtMac = makeInput("AA-BB-CC-DD-EE-FF", config.mac,
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS);
        cfgFieldsWrap.addView(edtMac);

        cfgFieldsWrap.addView(text("ПОРТ РЕТРАНСЛЯТОРА", 11f, MUTED, 600));
        edtPort = makeInput("5050", String.valueOf(config.port), InputType.TYPE_CLASS_NUMBER);
        cfgFieldsWrap.addView(edtPort);

        cfgFieldsWrap.addView(text("LAN IP КОМПЬЮТЕРА (ОПЦИОНАЛЬНО)", 11f, MUTED, 600));
        edtPcLan = makeInput("192.168.1.10", config.pcLanIp, InputType.TYPE_CLASS_TEXT);
        cfgFieldsWrap.addView(edtPcLan);

        cfgFieldsWrap.addView(text("ПАРОЛЬ / ТОКЕН ДОСТУПА (ОПЦИОНАЛЬНО)", 11f, MUTED, 600));
        edtToken = makeInput("Пароль PC Control", config.token,
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        cfgFieldsWrap.addView(edtToken);

        chkRequireToken = new CheckBox(this);
        chkRequireToken.setText("Требовать пароль (X-Auth-Token) для /wake");
        chkRequireToken.setTextColor(TEXT);
        chkRequireToken.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f);
        chkRequireToken.setChecked(config.requireToken);
        tintCheckBox(chkRequireToken);
        cfgFieldsWrap.addView(chkRequireToken);

        PillBtn btnSave = new PillBtn("Сохранить настройки", ST_RED, 13.5f, 14, 12, 46).radius(12);
        btnSave.setOnClickListener(v -> saveSettings());
        LinearLayout.LayoutParams slp = matchWrap();
        slp.topMargin = dp(10);
        cfgFieldsWrap.addView(btnSave, slp);

        cfgCard.addView(cfgFieldsWrap);
        root.addView(cfgCard);

        // 6. Live Event Journal Card
        LinearLayout logCard = card();
        logCard.addView(cardTitle("Журнал событий"));
        txtLog = text("", 11.5f, SUBTEXT, 400);
        txtLog.setTypeface(Typeface.MONOSPACE);
        txtLog.setBackground(rect(0xFF080808, 12, BORDER, 1));
        txtLog.setPadding(dp(12), dp(11), dp(12), dp(11));
        logCard.addView(txtLog, matchWrap());

        root.addView(logCard);

        return scroll;
    }

    private LinearLayout makeInnerRow(String title) {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setBackground(rect(SURFACE2, 14, BORDER, 1));
        row.setPadding(dp(13), dp(11), dp(11), dp(11));
        LinearLayout.LayoutParams lp = matchWrap();
        lp.bottomMargin = dp(8);
        row.setLayoutParams(lp);

        LinearLayout left = new LinearLayout(this);
        left.setOrientation(LinearLayout.VERTICAL);
        left.addView(text(title, 13f, TEXT, 600));
        TextView badge = text("Проверка...", 11.5f, MUTED, 500);
        badge.setPadding(0, dp(3), 0, 0);
        left.addView(badge);
        LinearLayout.LayoutParams leftLp = weight(1f);
        leftLp.rightMargin = dp(8);
        row.addView(left, leftLp);
        row.setTag(badge);
        return row;
    }

    private LinearLayout makeAddressRow(String title, String val) {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setBackground(rect(SURFACE2, 14, BORDER, 1));
        row.setPadding(dp(13), dp(10), dp(10), dp(10));
        LinearLayout.LayoutParams lp = matchWrap();
        lp.bottomMargin = dp(8);
        row.setLayoutParams(lp);

        LinearLayout left = new LinearLayout(this);
        left.setOrientation(LinearLayout.VERTICAL);
        TextView t = text(title, 10.5f, MUTED, 600);
        t.setLetterSpacing(0.05f);
        left.addView(t);
        TextView v = text(val, 12.5f, TEXT, 500);
        v.setTypeface(Typeface.MONOSPACE);
        v.setPadding(0, dp(3), 0, 0);
        left.addView(v);
        LinearLayout.LayoutParams leftLp = weight(1f);
        leftLp.rightMargin = dp(8);
        row.addView(left, leftLp);
        row.setTag(v);
        return row;
    }

    private void startStatusPulse() {
        if (statusPulse != null || statusDot == null) return;
        statusPulse = ValueAnimator.ofFloat(0f, 1f);
        statusPulse.setDuration(2000);
        statusPulse.setRepeatCount(ValueAnimator.INFINITE);
        statusPulse.addUpdateListener(anim -> {
            float f = (float) anim.getAnimatedValue();
            float k = (float) (0.5 - 0.5 * Math.cos(f * 2 * Math.PI));
            statusDot.setAlpha(1f - 0.55f * k);
            statusDot.setScaleX(1f + 0.3f * k);
            statusDot.setScaleY(1f + 0.3f * k);
        });
        statusPulse.start();
    }

    private void stopStatusPulse() {
        if (statusPulse != null) {
            statusPulse.cancel();
            statusPulse = null;
        }
        if (statusDot != null) {
            statusDot.setAlpha(1f);
            statusDot.setScaleX(1f);
            statusDot.setScaleY(1f);
        }
    }

    // ---- Android Background / Permission Helpers ----

    private boolean isBatteryOptimizationIgnored() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return true;
        try {
            PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
            return pm != null && pm.isIgnoringBatteryOptimizations(getPackageName());
        } catch (Exception e) {
            return false;
        }
    }

    private boolean hasNotificationPermission() {
        if (Build.VERSION.SDK_INT < 33) return true;
        return checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED;
    }

    private void requestBatteryOptimizationExemption() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return;
        try {
            Intent i = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS);
            i.setData(Uri.parse("package:" + getPackageName()));
            startActivity(i);
        } catch (Exception e) {
            try {
                startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
            } catch (Exception ex) {
                openAppDetailsSettings();
            }
        }
    }

    private void requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= 33) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQ_NOTIF);
        }
    }

    private void openOemBackgroundSettings() {
        Intent[] oemIntents = new Intent[]{
                new Intent().setComponent(new ComponentName("com.miui.securitycenter", "com.miui.permcenter.autostart.AutoStartManagementActivity")),
                new Intent().setComponent(new ComponentName("com.samsung.android.lool", "com.samsung.android.sm.battery.ui.BatteryActivity")),
                new Intent().setComponent(new ComponentName("com.huawei.systemmanager", "com.huawei.systemmanager.startupmgr.ui.StartupNormalAppListActivity")),
                new Intent().setComponent(new ComponentName("com.coloros.safecenter", "com.coloros.safecenter.permission.startup.StartupAppListActivity")),
                new Intent().setComponent(new ComponentName("com.oppo.safe", "com.oppo.safe.permission.startup.StartupAppListActivity")),
                new Intent().setComponent(new ComponentName("com.iqoo.secure", "com.iqoo.secure.ui.phoneoptimize.AddWhiteListActivity")),
                new Intent().setComponent(new ComponentName("com.asus.mobilemanager", "com.asus.mobilemanager.autostart.AutoStartActivity")),
        };
        for (Intent intent : oemIntents) {
            try {
                if (getPackageManager().resolveActivity(intent, PackageManager.MATCH_DEFAULT_ONLY) != null) {
                    startActivity(intent);
                    return;
                }
            } catch (Exception ignored) {}
        }
        openAppDetailsSettings();
    }

    private void openAppDetailsSettings() {
        try {
            Intent i = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS);
            i.setData(Uri.parse("package:" + getPackageName()));
            startActivity(i);
        } catch (Exception e) {
            Toast.makeText(this, "Откройте Настройки → Приложения → PcControl Ретранслятор", Toast.LENGTH_LONG).show();
        }
    }

    // ---- Relay Control & Settings ----

    private void toggleRelay() {
        if (RelayState.isRunning()) {
            RelayService.stopRelay(this);
        } else {
            if (!saveSettingsInternal(false)) return;
            RelayService.startRelay(this);
        }
    }

    private void triggerTestWake() {
        final String mac = edtMac.getText().toString().trim();
        final String pcLan = edtPcLan.getText().toString().trim();
        if (mac.isEmpty()) {
            Toast.makeText(this, "Сначала укажите MAC-адрес ПК", Toast.LENGTH_SHORT).show();
            return;
        }
        btnTestWake.setEnabled(false);
        new Thread(() -> {
            WolSender.WakeResult res = WolSender.send(mac, pcLan);
            RelayState.addLog(res.ok
                    ? "Тест WOL: отправлено " + res.packetsSent + " пакетов на " + mac
                    : "Тест WOL ошибка: " + res.error);
            runOnUiThread(() -> {
                btnTestWake.setEnabled(true);
                Toast.makeText(this, res.ok
                        ? "Magic Packet отправлен (" + res.packetsSent + " пакетов)"
                        : "Ошибка WOL: " + res.error, Toast.LENGTH_SHORT).show();
                refreshUi();
            });
        }).start();
    }

    private void saveSettings() {
        if (saveSettingsInternal(true)) {
            if (RelayState.isRunning()) {
                RelayService.restartRelay(this);
            }
            refreshUi();
        }
    }

    private boolean saveSettingsInternal(boolean showToast) {
        String macRaw = edtMac.getText().toString().trim();
        try {
            config.mac = WolSender.normalizeMac(macRaw);
            edtMac.setText(config.mac);
        } catch (IllegalArgumentException e) {
            Toast.makeText(this, "Некорректный MAC-адрес (пример: AA-BB-CC-DD-EE-FF)", Toast.LENGTH_LONG).show();
            return false;
        }

        int port;
        try {
            port = Integer.parseInt(edtPort.getText().toString().trim());
        } catch (NumberFormatException e) {
            port = -1;
        }
        if (port < 1024 || port > 65535) {
            Toast.makeText(this, "Порт должен быть от 1024 до 65535", Toast.LENGTH_SHORT).show();
            return false;
        }

        config.port = port;
        config.pcLanIp = edtPcLan.getText().toString().trim();
        config.token = edtToken.getText().toString().trim();
        config.requireToken = chkRequireToken.isChecked();
        config.autostartOnBoot = chkAutostart.isChecked();
        config.save(this);

        if (txtCfgSummary != null) {
            txtCfgSummary.setText("MAC: " + config.mac + " · :" + config.port);
        }
        if (showToast) {
            Toast.makeText(this, "Настройки сохранены", Toast.LENGTH_SHORT).show();
        }
        return true;
    }

    private void copyToClipboard(String textVal, String label) {
        if (textVal == null || textVal.isEmpty()) {
            Toast.makeText(this, label + " пока не определён", Toast.LENGTH_SHORT).show();
            return;
        }
        ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
        if (cm != null) {
            cm.setPrimaryClip(ClipData.newPlainText(label, textVal));
            Toast.makeText(this, "Скопировано: " + textVal, Toast.LENGTH_SHORT).show();
        }
    }

    private void refreshUi() {
        boolean running = RelayState.isRunning();
        int port = running ? RelayState.getActivePort() : config.port;

        if (running) {
            statusDot.setBackground(oval(EMERALD_DOT));
            startStatusPulse();
            statusPillText.setText("АКТИВЕН · :" + port);
            statusPillText.setTextColor(GREEN_TEXT);
            btnToggleRelay.setText("ОСТАНОВИТЬ РЕТРАНСЛЯТОР");
            btnToggleRelay.setStyle(ST_DANGER);
            txtHeroHint.setText("Слушает запросы /wake в фоне · Включений за сеанс: " + RelayState.getWakeCount());
        } else {
            stopStatusPulse();
            statusDot.setBackground(oval(MUTED));
            statusPillText.setText("ОСТАНОВЛЕН");
            statusPillText.setTextColor(SUBTEXT);
            btnToggleRelay.setText("ЗАПУСТИТЬ РЕТРАНСЛЯТОР");
            btnToggleRelay.setStyle(ST_WOL);
            String err = RelayState.getLastError();
            txtHeroHint.setText(err.isEmpty()
                    ? "Нажмите кнопку выше — ретранслятор запустится как постоянная фоновая служба."
                    : "Ошибка: " + err);
        }

        // Battery check
        boolean batOk = isBatteryOptimizationIgnored();
        badgeBattery.setText(batOk ? "✓ Ограничения сняты" : "! Требуется — иначе Android закроет в фоне");
        badgeBattery.setTextColor(batOk ? GREEN_TEXT : AMBER);
        btnBattery.setVisibility(batOk ? View.GONE : View.VISIBLE);

        // Notification check
        boolean notifOk = hasNotificationPermission();
        badgeNotif.setText(notifOk ? "✓ Разрешены" : "! Рекомендуется включить");
        badgeNotif.setTextColor(notifOk ? GREEN_TEXT : AMBER);
        btnNotif.setVisibility(notifOk ? View.GONE : View.VISIBLE);

        // Local IPs
        String[] ips = WolSender.detectLocalIps();
        String wifiIp = ips[0];
        String tsIp = ips[1];
        detectedWifiUrl = wifiIp.isEmpty() ? "" : ("http://" + wifiIp + ":" + port);
        detectedTsUrl = tsIp.isEmpty() ? "" : ("http://" + tsIp + ":" + port);

        txtTsUrl.setText(tsIp.isEmpty() ? "Не найден (включите Tailscale)" : detectedTsUrl);
        txtTsUrl.setTextColor(tsIp.isEmpty() ? AMBER : GREEN_TEXT);
        btnCopyTs.setEnabled(!tsIp.isEmpty());

        txtWifiUrl.setText(wifiIp.isEmpty() ? "Нет Wi-Fi подключения" : detectedWifiUrl);
        txtWifiUrl.setTextColor(wifiIp.isEmpty() ? AMBER : TEXT);
        btnCopyWifi.setEnabled(!wifiIp.isEmpty());

        txtLog.setText(RelayState.getLogsText());
    }
}
