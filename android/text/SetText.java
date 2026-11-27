package dev.cuttlefish.cfctl.text;

import android.accessibilityservice.AccessibilityServiceInfo;
import android.app.Activity;
import android.app.Instrumentation;
import android.app.UiAutomation;
import android.os.Bundle;
import android.os.SystemClock;
import android.util.Base64;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;

public class SetText extends Instrumentation {
    private Bundle args;

    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        args = arguments;
        start();
    }

    private AccessibilityNodeInfo focusedField(UiAutomation ui) {
        if (args.containsKey("display")) {
            int display = Integer.parseInt(args.getString("display"));
            if (display <= 0) throw new IllegalStateException("expected secondary display");
            java.util.List<AccessibilityWindowInfo> windows = ui.getWindowsOnAllDisplays().get(display);
            if (windows != null) for (AccessibilityWindowInfo window : windows) {
                if (window.getType() != AccessibilityWindowInfo.TYPE_APPLICATION || !window.isFocused()) continue;
                AccessibilityNodeInfo root = window.getRoot();
                if (root != null) return root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
            }
            return null;
        }
        AccessibilityNodeInfo root = ui.getRootInActiveWindow();
        long until = SystemClock.uptimeMillis() + 4000;
        while (root == null && SystemClock.uptimeMillis() < until) {
            SystemClock.sleep(100);
            root = ui.getRootInActiveWindow();
        }
        if (root == null) throw new IllegalStateException("active window unavailable");
        ArrayDeque<AccessibilityNodeInfo> nodes = new ArrayDeque<>();
        nodes.add(root);
        AccessibilityNodeInfo match = null;
        while (!nodes.isEmpty()) {
            AccessibilityNodeInfo node = nodes.removeFirst();
            if (node.isFocused() && node.isVisibleToUser()) {
                if (match != null) throw new IllegalStateException("multiple focused nodes");
                match = node;
            }
            for (int i = 0; i < node.getChildCount(); i++) {
                AccessibilityNodeInfo child = node.getChild(i);
                if (child != null) nodes.addLast(child);
            }
        }
        return match;
    }

    private String fieldPath(AccessibilityNodeInfo node) {
        StringBuilder path = new StringBuilder();
        AccessibilityNodeInfo parent;
        while ((parent = node.getParent()) != null) {
            int index = 0;
            while (index < parent.getChildCount() && !node.equals(parent.getChild(index))) index++;
            if (index == parent.getChildCount()) throw new IllegalStateException("field hierarchy changed");
            path.insert(0, "/" + index);
            node = parent;
        }
        return path.toString();
    }

    private String focusedWindow(UiAutomation ui) {
        int target = Integer.parseInt(args.getString("display"));
        String pkg = java.util.regex.Pattern.quote(args.getString("pkg"));
        java.util.regex.Pattern window = java.util.regex.Pattern.compile(
                "mCurrentFocus=Window\\{([0-9a-f]+) u[0-9]+ " + pkg + "/.+\\}");
        boolean selected = false;
        try (java.io.BufferedReader reader = new java.io.BufferedReader(new java.io.InputStreamReader(
                new android.os.ParcelFileDescriptor.AutoCloseInputStream(
                        ui.executeShellCommand("dumpsys window displays")), StandardCharsets.UTF_8))) {
            String line;
            while ((line = reader.readLine()) != null) {
                line = line.trim();
                if (line.startsWith("Display: mDisplayId=")) {
                    selected = line.matches("Display: mDisplayId=" + target + "(?: .*|$)");
                } else if (selected) {
                    java.util.regex.Matcher match = window.matcher(line);
                    if (match.matches()) return match.group(1);
                }
            }
        } catch (java.io.IOException failure) {
            throw new IllegalStateException("cannot read focused window", failure);
        }
        throw new IllegalStateException("target window is no longer focused");
    }

    @Override public void onStart() {
        Bundle result = new Bundle();
        try {
            UiAutomation ui = getUiAutomation(UiAutomation.FLAG_DONT_SUPPRESS_ACCESSIBILITY_SERVICES);
            AccessibilityServiceInfo info = ui.getServiceInfo();
            info.flags |= AccessibilityServiceInfo.FLAG_REPORT_VIEW_IDS;
            if (args.containsKey("display")) info.flags |= AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS;
            ui.setServiceInfo(info);
            AccessibilityNodeInfo node = focusedField(ui);
            if (args.containsKey("display")) {
                long until = SystemClock.uptimeMillis() + 2500;
                while ((node == null || !node.isEditable()) && SystemClock.uptimeMillis() < until) {
                    SystemClock.sleep(100);
                    node = focusedField(ui);
                }
            }
            if (node == null || !node.isEditable() || node.isPassword() || !node.isEnabled()
                    || !"android.widget.EditText".contentEquals(node.getClassName())
                    || !args.getString("pkg").equals(String.valueOf(node.getPackageName()))) {
                throw new IllegalStateException("no matching focused editable field");
            }
            if (args.containsKey("display")) {
                String text = node.getText() == null || node.isShowingHintText() ? "" : node.getText().toString();
                String original = Base64.encodeToString(text.getBytes(StandardCharsets.UTF_8), Base64.NO_WRAP);
                String identity = focusedWindow(ui) + "/" + node.getViewIdResourceName()
                        + "/" + node.getContentDescription() + fieldPath(node);
                String field = Base64.encodeToString(identity.getBytes(StandardCharsets.UTF_8), Base64.NO_WRAP);
                if ("read".equals(args.getString("operation"))) {
                    result.putString("original", original);
                    result.putString("field", field);
                    result.putString("cfctl","ok");
                    finish(Activity.RESULT_OK,result);
                    return;
                }
                if (!original.equals(args.getString("original"))) {
                    throw new IllegalStateException("field contents changed");
                }
                if (!field.equals(args.getString("field"))) {
                    throw new IllegalStateException("target window or field selector changed");
                }
            }
            String key = args.getString("key");
            String selector = args.getString("selector");
            if (("resource-id".equals(key) && !selector.equals(node.getViewIdResourceName()))
                    || ("content-desc".equals(key) && !selector.contentEquals(
                            node.getContentDescription() == null ? "" : node.getContentDescription()))) {
                throw new IllegalStateException("field selector changed");
            }
            String value = new String(Base64.decode(args.getString("value"),
                    Base64.DEFAULT), StandardCharsets.UTF_8);
            Bundle action = new Bundle();
            action.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, value);
            if (!node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, action)) {
                throw new IllegalStateException("field rejected ACTION_SET_TEXT");
            }
            result.putString("cfctl", "ok");
            finish(Activity.RESULT_OK, result);
        } catch (RuntimeException ex) {
            result.putString("cfctl", ex.toString());
            finish(Activity.RESULT_CANCELED, result);
        }
    }
}
