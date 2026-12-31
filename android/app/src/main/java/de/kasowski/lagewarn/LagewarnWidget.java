package de.kasowski.lagewarn;

import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.widget.RemoteViews;

/** Homescreen-Widget: zeigt die Warnstufe der Lagelage. */
public class LagewarnWidget extends AppWidgetProvider {
    static final String AKTION = "de.kasowski.lagewarn.WIDGET";
    static final String[] TEXTE = {"Ruhig", "Beobachten", "Erhöht", "Hoch", "Kritisch"};
    static final int[] FARBEN = {0xFF2EA043, 0xFFD29922, 0xFFF0883E, 0xFFE5534B, 0xFFFF4D6D};

    @Override
    public void onUpdate(Context c, AppWidgetManager m, int[] ids) {
        SharedPreferences p = c.getSharedPreferences("lagewarn", Context.MODE_PRIVATE);
        int stufe = p.getInt("stufe", 0);
        for (int id : ids) m.updateAppWidget(id, baue(c, stufe, "Stand " + p.getLong("widget_ts", 0)));
    }

    @Override
    public void onReceive(Context c, Intent i) {
        super.onReceive(c, i);
        if (AKTION.equals(i.getAction())) {
            int stufe = i.getIntExtra("stufe", 0);
            String text = i.getStringExtra("text");
            c.getSharedPreferences("lagewarn", Context.MODE_PRIVATE).edit()
                    .putLong("widget_ts", System.currentTimeMillis() / 1000).apply();
            AppWidgetManager m = AppWidgetManager.getInstance(c);
            int[] ids = m.getAppWidgetIds(new android.content.ComponentName(c, LagewarnWidget.class));
            for (int id : ids) m.updateAppWidget(id, baue(c, stufe, "Stufe " + stufe + " · " + text));
        }
    }

    RemoteViews baue(Context c, int stufe, String text) {
        RemoteViews v = new RemoteViews(c.getPackageName(), R.layout.lagewarn_widget);
        int s = Math.min(4, Math.max(0, stufe));
        v.setTextViewText(R.id.widgetZahl, String.valueOf(s));
        v.setTextViewText(R.id.widgetText, TEXTE[s]);
        v.setTextViewText(R.id.widgetFein, text);
        v.setInt(R.id.widgetZahl, "setTextColor", FARBEN[s]);
        v.setInt(R.id.widgetText, "setTextColor", FARBEN[s]);
        Intent o = new Intent(c, MainActivity.class);
        android.app.PendingIntent pi = android.app.PendingIntent.getActivity(c, 0, o,
                android.app.PendingIntent.FLAG_UPDATE_CURRENT | android.app.PendingIntent.FLAG_IMMUTABLE);
        v.setOnClickPendingIntent(R.id.widgetBox, pi);
        return v;
    }
}