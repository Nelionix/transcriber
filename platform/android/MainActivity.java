package io.github.nelionix.transcriber;

import android.Manifest;
import android.app.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.content.res.*;
import android.graphics.*;
import android.graphics.drawable.*;
import android.net.Uri;
import android.os.Bundle;
import android.view.*;
import android.widget.*;
import java.io.*;
import java.nio.file.Files;
import java.util.concurrent.*;
import io.github.nelionix.transcriber.TapeView.Key;

public final class MainActivity extends Activity implements Transport.Listener {
    private static final int IMPORT=1, AUDIO=2, SAVE=3, EXPORT=4, MIC=5;
    private static final int FULL=ViewGroup.LayoutParams.MATCH_PARENT, AUTO=ViewGroup.LayoutParams.WRAP_CONTENT;
    private final ExecutorService worker=Executors.newSingleThreadExecutor();
    private volatile Thread active;
    private volatile boolean cancelled;
    private SharedPreferences prefs;
    private Models store;
    private Models.Model model,choice;
    private Transport transport;
    private boolean busy,catalog,dark,dirty;
    private File exportDraft;
    private int pendingExport;
    private boolean stateSaved;
    private Models.Model damaged;
    private Models.Model tinyChoice=TinyCatalog.LANGUAGES[0];
    private Button language;
    private int paper,ink,muted,red;
    private LinearLayout layout;
    private TapeView tape;
    private ReliefView relief;
    private Switch background;
    private boolean foreground;
    private SeekBar seek;
    private Key record,stop,play,open,mark,theme;
    private Button main,save,saveAudio,marker,modes,cancel;
    private TextView status,transcript;
    private ProgressBar progress;
    private RadioGroup options;
    private String message="",text="";

    private int dp(int value) { return Math.round(value*getResources().getDisplayMetrics().density); }
    private LinearLayout row() {
        LinearLayout row=new LinearLayout(this);
        row.setGravity(Gravity.CENTER_VERTICAL);
        layout.addView(row,new LinearLayout.LayoutParams(FULL,AUTO));
        return row;
    }
    private TextView label(String value,int size,int color) {
        TextView view=new TextView(this);
        view.setText(value);
        view.setTextColor(color);
        view.setTextSize(size);
        view.setLineSpacing(dp(2),1);
        view.setPadding(0,dp(8),0,dp(8));
        layout.addView(view);
        return view;
    }
    private Button action(LinearLayout parent,String name,boolean primary,View.OnClickListener tap) {
        Button b=new Button(this);
        b.setText(name);
        b.setAllCaps(false);
        b.setTextSize(15);
        b.setTextColor(primary?paper:ink);
        b.setMinWidth(0);
        b.setMinHeight(dp(48));
        b.setPadding(dp(8),dp(6),dp(8),dp(6));
        b.setStateListAnimator(null);
        GradientDrawable bg=new GradientDrawable();
        bg.setColor(primary?ink:Color.TRANSPARENT);
        bg.setCornerRadius(dp(5));
        b.setBackground(new RippleDrawable(ColorStateList.valueOf(0x50888888),bg,null));
        b.setOnClickListener(tap);
        parent.addView(b,new LinearLayout.LayoutParams(parent==layout?FULL:AUTO,AUTO));
        return b;
    }
    private Key key(LinearLayout parent,int icon,String title,View.OnClickListener tap) {
        Key b=new Key(this,icon,title,icon==Key.RECORD?red:ink,tap);
        parent.addView(b,new LinearLayout.LayoutParams(0,dp(62),1));
        return b;
    }
    private void enable(View b,boolean enabled) {
        b.setEnabled(enabled);
        b.setAlpha(enabled?1f:.42f);
    }
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        prefs=getSharedPreferences("settings",MODE_PRIVATE);
        store=new Models(getFilesDir().toPath());
        transport=new Transport(this,this);
        // Reuse only a selection which passed the inference check.
        String previous=prefs.getString("model",null);
        for(Models.Model item:Models.ALL) {
            if(item.version.equals(previous)&&store.installed(item)) model=item;
        }
        choice=model;
        if(choice==null) for(Models.Model item:Models.ALL) {
            if(store.installed(item)) { choice=item;break; }
        }
        if(choice!=null&&choice.language!=null) tinyChoice=choice;
        File voice=null;
        if(state!=null) {
            voice=cacheFile(state.getString("voice"),"voice-",".m4a");
            pendingExport=state.getInt("export");
            exportDraft=cacheFile(state.getString("draft"),"export-",".txt");
            if(exportDraft!=null) try {
                text=new String(Files.readAllBytes(exportDraft.toPath()),java.nio.charset.StandardCharsets.UTF_8);
                dirty=state.getBoolean("dirty");
            } catch(IOException e) { message="Не удалось восстановить текст."; }
        }
        build();
        if(voice!=null) transport.restore(voice,state.getBoolean("unsaved"));
        // Expire only this app's abandoned snapshots. Keep the restored session.
        File[] cache=getCacheDir().listFiles();
        if(cache!=null) for(File file:cache) {
            if(file.equals(voice)||file.equals(exportDraft)) continue;
            if(file.getName().matches("(voice-[a-zA-Z0-9_-]+[.]m4a|export-[a-zA-Z0-9_-]+[.]txt)") &&
                System.currentTimeMillis()-file.lastModified()>86400000L) file.delete();
        }
    }
    private File cacheFile(String name,String prefix,String suffix) {
        if(name==null || !name.startsWith(prefix) || !name.endsWith(suffix) ||
            !name.equals(new File(name).getName())) return null;
        File file=new File(getCacheDir(),name);
        return file.isFile() && file.length()>0 ? file : null;
    }
    @Override protected void onSaveInstanceState(Bundle state) {
        if(transport.recording()) transport.stop();
        state.putString("voice",transport.localName());
        state.putBoolean("unsaved",transport.unsaved);
        state.putInt("export",pendingExport);
        state.putBoolean("dirty",dirty);
        if(exportDraft!=null) state.putString("draft",exportDraft.getName());
        stateSaved=true;
        super.onSaveInstanceState(state);
    }
    private void endExport() {
        pendingExport=0;
        if(exportDraft!=null) exportDraft.delete();
        exportDraft=null;
    }
    @Override public void onConfigurationChanged(Configuration config) {
        super.onConfigurationChanged(config);
        if(!prefs.contains("dark") && dark!=systemDark()) build();
    }
    private boolean systemDark() {
        return (getResources().getConfiguration().uiMode&Configuration.UI_MODE_NIGHT_MASK)==Configuration.UI_MODE_NIGHT_YES;
    }
    private void build() {
        dark=prefs.getBoolean("dark",systemDark());
        paper=dark?0xff0e0c0c:0xfff9f6ef;
        ink=dark?0xfffaf7f0:0xff201e1c;
        muted=dark?0xffb7afad:0xff685f5b;
        red=dark?0xffff414c:0xffaf1726;
        getWindow().setStatusBarColor(paper);
        getWindow().setNavigationBarColor(paper);
        getWindow().getDecorView().setSystemUiVisibility(dark?0:
            View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR|View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        ScrollView scroll=new ScrollView(this);
        scroll.setFitsSystemWindows(true);
        scroll.setFillViewport(true);
        if(android.os.Build.VERSION.SDK_INT>=29) scroll.setForceDarkAllowed(false);
        scroll.setBackgroundColor(paper);
        layout=new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setClipToPadding(false);
        layout.setPadding(dp(22),dp(10),dp(22),0);
        FrameLayout.LayoutParams params=new FrameLayout.LayoutParams(FULL,AUTO,Gravity.CENTER_HORIZONTAL);
        int width=getResources().getConfiguration().screenWidthDp;
        if(width>520) params.width=dp(520);
        scroll.addView(layout,params);
        setContentView(scroll);
        LinearLayout header=row();
        modes=action(header,catalog?"‹  Назад":"Настройки",false,v->{
            transport.pause();
            catalog=!catalog;
            message="";
            build();
        });
        modes.setTextColor(red);
        TextView title=new TextView(this);
        title.setText(catalog?"Настройки":"Transcriber");
        title.setTextSize(16);
        title.setTextColor(ink);
        title.setGravity(Gravity.CENTER);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        header.addView(title,new LinearLayout.LayoutParams(0,AUTO,1));
        theme=new Key(this,dark?Key.SUN:Key.MOON,dark?"Светлая тема":"Тёмная тема",ink,v->{
            prefs.edit().putBoolean("dark",!dark).apply();
            build();
        });
        header.addView(theme,new LinearLayout.LayoutParams(dp(64),dp(48)));
        relief=new ReliefView(this,dark);
        relief.setForegroundActive(foreground);
        relief.setVisibility(prefs.getBoolean("relief",true)?View.VISIBLE:View.GONE);
        scroll.setOnScrollChangeListener((view,x,y,oldX,oldY)->relief.invalidate());
        if(catalog) modelPicker(); else recorder();
        status=label(message,14,muted);
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        progress=new ProgressBar(this,null,android.R.attr.progressBarStyleHorizontal);
        progress.setProgressTintList(ColorStateList.valueOf(red));
        progress.setIndeterminateTintList(ColorStateList.valueOf(red));
        progress.setIndeterminate(true);
        layout.addView(progress);
        cancel=action(layout,"Отменить",false,v->interrupt());
        if(catalog) {
            label("GigaAM от istupakov и TinyASR от TelegramMessenger на Hugging Face. Проверка SHA-256. Для импорта TinyASR выберите язык и добавьте пакет .tzf.gz и silero_vad.onnx.gz.",14,muted);
            open=null;
            save=action(layout,"Импортировать с устройства",false,v->choose(IMPORT));
            appearance();
            label(BuildInfo.TITLE,13,muted);
        } else {
            saveAudio=action(layout,"Сохранить M4A",false,v->choose(EXPORT));
            save=action(layout,"Сохранить текст",false,v->choose(SAVE));
            transcript=label(text,18,ink);
            transcript.setTextIsSelectable(true);
            transcript.setSaveEnabled(false);
        }
        LinearLayout.LayoutParams field=new LinearLayout.LayoutParams(FULL,dp(100),1);
        field.setMargins(-dp(22),0,-dp(22),0);
        layout.addView(relief,field);
        onState(null);
    }
    private void appearance() {
        background=new Switch(this);
        background.setText("Фон «Рельеф»");
        background.setTextSize(16);
        background.setTextColor(ink);
        background.setMinHeight(dp(56));
        background.setThumbTintList(new ColorStateList(
            new int[][]{{android.R.attr.state_checked},{}},new int[]{red,muted}));
        background.setTrackTintList(ColorStateList.valueOf((muted&0xffffff)|0x60000000));
        background.setChecked(relief.getVisibility()==View.VISIBLE);
        background.setOnCheckedChangeListener((view,enabled)->{
            prefs.edit().putBoolean("relief",enabled).apply();
            relief.setVisibility(enabled?View.VISIBLE:View.GONE);
        });
        layout.addView(background,new LinearLayout.LayoutParams(FULL,AUTO));
    }
    private void recorder() {
        tape=new TapeView(this,red,muted);
        layout.addView(tape,new LinearLayout.LayoutParams(FULL,AUTO));
        seek=new SeekBar(this);
        seek.setContentDescription("Позиция в записи");
        seek.setPadding(dp(7),0,dp(7),0);
        seek.setProgressDrawable(new ColorDrawable(Color.TRANSPARENT));
        GradientDrawable dot=new GradientDrawable();
        dot.setShape(GradientDrawable.OVAL);
        dot.setColor(red);
        dot.setSize(dp(12),dp(12));
        seek.setThumb(dot);
        seek.setThumbOffset(dp(6));
        seek.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            public void onProgressChanged(SeekBar s,int ms,boolean user) { if(user) transport.seek(ms); }
            public void onStartTrackingTouch(SeekBar s) {}
            public void onStopTrackingTouch(SeekBar s) {}
        });
        LinearLayout.LayoutParams overlay=new LinearLayout.LayoutParams(FULL,dp(48));
        overlay.topMargin=-dp(46);
        layout.addView(seek,overlay);
        LinearLayout controls=row();
        record=key(controls,Key.RECORD,"Записать",v->confirmReplace(this::microphone));
        stop=key(controls,Key.STOP,"Остановить",v->transport.stop());
        play=key(controls,Key.PLAY,"Воспроизвести",v->transport.toggle());
        open=key(controls,Key.OPEN,"Открыть файл",v->confirmReplace(()->choose(AUDIO)));
        mark=key(controls,Key.MARK,"Поставить метку",v->{
            transport.mark=transport.position;
            onState(null);
        });
        marker=action(layout,"",false,v->transport.seek(transport.mark));
        marker.setTextColor(red);
        if(model!=null) label(model.title(),14,muted);
        main=action(layout,"",true,v->{
            if(model==null) { catalog=true; message=""; build(); }
            else if(transport.clip==null) choose(AUDIO);
            else if(dirty) confirmReplace(this::recognize);
            else recognize();
        });
    }
    private void modelPicker() {
        label("Распознавание на телефоне",21,ink).setTypeface(Typeface.DEFAULT_BOLD);
        options=new RadioGroup(this);
        layout.addView(options);
        for(Models.Model item:new Models.Model[]{Models.GIGA[0],Models.GIGA[1],tinyChoice}) {
            RadioButton radio=new RadioButton(this);
            radio.setId(View.generateViewId());
            radio.setText(item.title()+"\n"+(item==damaged?"Требуется повторная загрузка":item==model?"Используется":store.installed(item)?"На устройстве":
                Math.round(item.bytes()/1e6)+" МБ"));
            radio.setTextColor(ink);
            radio.setTextSize(16);
            radio.setButtonTintList(ColorStateList.valueOf(red));
            radio.setPadding(dp(10),dp(14),0,dp(14));
            radio.setOnClickListener(v->{choice=item;onState("");});
            options.addView(radio,new RadioGroup.LayoutParams(FULL,AUTO));
            if(item==choice) options.check(radio.getId());
        }
        language=action(layout,"Язык TinyASR · "+tinyChoice.label,false,v->{
            String[] labels=new String[TinyCatalog.LANGUAGES.length];
            int checked=0;
            for(int i=0;i<labels.length;i++) {
                Models.Model item=TinyCatalog.LANGUAGES[i];
                labels[i]=item.label+(store.installed(item)?" · На устройстве":"");
                if(item==tinyChoice) checked=i;
            }
            new AlertDialog.Builder(this).setTitle("Язык записи")
                .setSingleChoiceItems(labels,checked,(dialog,index)->{
                    choice=tinyChoice=TinyCatalog.LANGUAGES[index];
                    dialog.dismiss();
                    message="";
                    build();
                }).show();
        });
        main=action(layout,"",true,v->{
            if(choice==model && model!=null) { catalog=false;message="";build(); }
            else install(choice,choice==damaged||!store.installed(choice));
        });
    }
    @Override public void onTime() {
        if(catalog) return;
        tape.position(transport.position,transport.duration,transport.mark,transport.recording());
        seek.setProgress(transport.position);
    }
    @Override public void onState(String info) {
        if(info!=null) message=info;
        boolean live=transport.recording();
        if(live) getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        else getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        enable(modes,!busy&&!live);
        enable(theme,!busy);
        status.setText(message);
        status.setVisibility(message.isEmpty()?View.GONE:View.VISIBLE);
        cancel.setVisibility(busy?View.VISIBLE:View.GONE);
        progress.setVisibility(busy?View.VISIBLE:View.GONE);
        enable(save,!busy&&!live);
        if(catalog) {
            enable(language,!busy);
            for(int i=0;i<options.getChildCount();i++) enable(options.getChildAt(i),!busy);
            main.setText(choice==null||choice==damaged||!store.installed(choice)?"Скачать":choice==model?"К записи":"Использовать");
            enable(main,choice!=null&&!busy);
            return;
        }
        enable(record,!live&&!busy);
        enable(stop,live||transport.ready);
        enable(open,!live&&!busy);
        enable(play,transport.ready&&!busy);
        enable(mark,transport.ready||live);
        mark.setSelected(transport.mark>=0);
        marker.setVisibility(transport.mark>=0&&!live?View.VISIBLE:View.GONE);
        marker.setText("К метке   "+TapeView.stamp(Math.max(0,transport.mark)));
        play.setSymbol(transport.playing?Key.PAUSE:Key.PLAY,transport.playing?"Пауза":"Воспроизвести");
        seek.setVisibility(live?View.INVISIBLE:View.VISIBLE);
        seek.setEnabled(transport.ready);
        seek.setMax(Math.max(1,transport.duration));
        main.setText(model==null?"Выбрать модель":transport.clip==null?"Открыть файл":"Расшифровать");
        main.setVisibility(live?View.GONE:View.VISIBLE);
        enable(main,!busy);
        saveAudio.setVisibility(transport.localRecording()&&!busy?View.VISIBLE:View.GONE);
        save.setVisibility(!text.isEmpty()&&!busy?View.VISIBLE:View.GONE);
        onTime();
    }
    private void confirmReplace(Runnable next) {
        if(!dirty&&!transport.unsaved) { next.run();return; }
        AlertDialog confirm=new AlertDialog.Builder(this,dark?android.R.style.Theme_Material_Dialog_Alert:
            android.R.style.Theme_Material_Light_Dialog_Alert)
            .setMessage("Продолжить без сохранения записи или текста?")
            .setPositiveButton("Продолжить",(dialog,id)->next.run())
            .setNegativeButton("Отмена",null).show();
        confirm.getButton(AlertDialog.BUTTON_POSITIVE).setTextColor(red);
        confirm.getButton(AlertDialog.BUTTON_NEGATIVE).setTextColor(ink);
    }
    private void microphone() {
        if(checkSelfPermission(Manifest.permission.RECORD_AUDIO)==PackageManager.PERMISSION_GRANTED) startRecording();
        else requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO},MIC);
    }
    private void clearText() {
        dirty=false;
        text="";
        transcript.setText("");
    }
    private void startRecording() {
        clearText();
        transport.record();
    }
    @Override public void onRequestPermissionsResult(int code,String[] permissions,int[] results) {
        super.onRequestPermissionsResult(code,permissions,results);
        if(code!=MIC) return;
        if(results.length>0&&results[0]==PackageManager.PERMISSION_GRANTED) startRecording();
        else onState("Для записи нужен доступ к микрофону.");
    }
    private void choose(int code) {
        transport.pause();
        boolean writing=code==SAVE||code==EXPORT;
        if(writing) {
            if(code==SAVE && text.isEmpty() || code==EXPORT && !transport.localRecording()) {
                onState("Нет данных для сохранения.");
                return;
            }
            // Only stage text during an explicit export. Never send text via the saved-state Bundle.
            endExport();
            pendingExport=code;
            if(!text.isEmpty()) try {
                exportDraft=File.createTempFile("export-",".txt",getCacheDir());
                Files.write(exportDraft.toPath(),text.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            } catch(IOException e) {
                endExport();
                onState("Недостаточно места для сохранения текста.");
                return;
            }
        }
        Intent intent=new Intent(writing?Intent.ACTION_CREATE_DOCUMENT:Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.putExtra(Intent.EXTRA_LOCAL_ONLY,true);
        intent.setType(code==SAVE?"text/plain":code==EXPORT?"audio/mp4":"*/*");
        if(code==IMPORT) intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE,true);
        if(writing) intent.putExtra(Intent.EXTRA_TITLE,code==SAVE?"Расшифровка.txt":"Запись.m4a");
        try { startActivityForResult(intent,code); }
        catch(ActivityNotFoundException e) { if(writing) endExport(); onState("Нет системного приложения для выбора файлов."); }
    }
    private byte[] graph() throws IOException {
        try(InputStream input=getAssets().open("gigaam_v4.onnx")) {
            ByteArrayOutputStream data=new ByteArrayOutputStream();
            byte[] buf=new byte[8192];
            for(int n;(n=input.read(buf))!=-1;) data.write(buf,0,n);
            return data.toByteArray();
        }
    }
    private SpeechEngine engine(Models.Model item) throws Exception {
        try { store.verify(item); }
        catch(IOException error) {
            if("SHA-256".equals(error.getMessage())) runOnUiThread(()->{
                damaged=item;
                if(model==item) model=null;
            });
            throw error;
        }
        String weights=store.path(item.weights).toString();
        if(item.language!=null) return new TinyASR(weights,store.path(item.companion).toString(),item.language);
        return new Recognizer(weights,graph(),Files.readAllLines(store.path(item.companion)));
    }
    private void interrupt() {
        cancelled=true;
        Thread t=active;
        if(t!=null) t.interrupt();
    }
    private interface Job { String run() throws Exception; }
    private void submit(String initial,String failure,Job job) {
        busy=true;
        cancelled=false;
        progress.setIndeterminate(true);
        onState(initial);
        worker.execute(()->{
            active=Thread.currentThread();
            String result="";
            try {
                if(!cancelled) result=job.run();
            } catch(Exception | LinkageError error) {
                result="space".equals(error.getMessage())?"Недостаточно места для модели.":
                    "SHA-256".equals(error.getMessage())?"Файл не прошёл проверку SHA-256.":failure;
            } finally {
                active=null;
                String end=result;
                runOnUiThread(()->{
                    busy=false;
                    if(!isDestroyed()) onState(cancelled?"Остановлено":end);
                });
            }
        });
    }
    private String activate(Models.Model item) throws Exception {
        if(item==null) return "Детектор сохранён. Выберите язык и добавьте пакет TinyASR.";
        if(!store.installed(item)) return item.language==null?"Добавьте веса и словарь одной модели.":"Добавьте пакет TinyASR и silero_vad.onnx.gz.";
        try(SpeechEngine engine=engine(item)) { engine.recognize(new float[16000]); }
        runOnUiThread(()->{
            if(isDestroyed()||cancelled) return;
            if(damaged==item) damaged=null;
            if(item.language!=null) tinyChoice=item;
            model=choice=item;
            prefs.edit().putString("model",item.version).apply();
            catalog=false;
            build();
        });
        return "Модель готова";
    }
    private void install(Models.Model item,boolean download) {
        submit(download?"Скачиваем модель…":"Проверяем модель…",
            "Не удалось подготовить модель. Проверьте соединение и свободную память.",()->{
            if(download) store.download(item,(done,total)->runOnUiThread(()->{
                if(isDestroyed()||cancelled) return;
                progress.setIndeterminate(false);
                progress.setMax(total);
                progress.setProgress(done);
                status.setText(done==total?"Проверяем модель…":"Скачано "+(done/1000000)+" из "+(total/1000000)+" МБ");
            }));
            return activate(item);
        });
    }
    private Models.Model importFile(Uri uri) throws Exception {
        if(!"content".equals(uri.getScheme())) throw new IOException();
        try(InputStream in=getContentResolver().openInputStream(uri)) {
            Models.Model imported=store.install(in,null,0,0,null);
            if(imported==null) return null;
            if(imported.weights.name.equals(tinyChoice.weights.name)) return tinyChoice;
            return imported;
        }
    }
    private void recognize() {
        transport.pause();
        clearText();
        Uri clip=transport.clip;
        Models.Model item=model;
        submit("Распознаём на устройстве…","Проверьте кодек и свободную память. Попробуйте M4A (AAC) или WAV.",()->{
            boolean[] found={false};
            try(SpeechEngine engine=engine(item)) {
                new Audio(engine,part->{
                    found[0]=true;
                    runOnUiThread(()->{
                        if(!isDestroyed()&&!cancelled) {
                            dirty=true;
                            text+=part;
                            transcript.append(part);
                        }
                    });
                }).decode(this,clip);
            }
            return !found[0]?"Речь не найдена":"Расшифровка готова";
        });
    }
    @Override protected void onActivityResult(int code,int result,Intent data) {
        super.onActivityResult(code,result,data);
        if(code==SAVE || code==EXPORT) {
            boolean valid=pendingExport==code;
            endExport();
            if(!valid) { onState("Сеанс завершён. Выберите запись заново."); return; }
        }
        if(result!=RESULT_OK || data==null) return;
        Uri uri=data.getData();
        if(code==IMPORT) {
            submit("Проверяем файлы…","Выберите файлы одной модели GigaAM или TinyASR.",()->{
                ClipData files=data.getClipData();
                if(files==null) {
                    Models.Model single=importFile(uri);
                    return activate(single==null&&store.installed(tinyChoice)?tinyChoice:single);
                }
                Models.Model last=null;
                for(int i=0;i<files.getItemCount();i++) {
                    Models.Model part=importFile(files.getItemAt(i).getUri());
                    if(part!=null) last=part;
                }
                return activate(last);
            });
        } else if(uri==null||!"content".equals(uri.getScheme())) {
            onState("Выберите локальный файл.");
        } else if(code==AUDIO) {
            clearText();
            transport.clear();
            transport.open(uri);
        } else if(code==SAVE||code==EXPORT) {
            String content=text;
            File source=cacheFile(transport.localName(),"voice-",".m4a");
            if((code==SAVE && content.isEmpty()) || (code==EXPORT && source==null)) {
                onState("Материал недоступен. Файл не записан.");
                return;
            }
            submit("Сохраняем…","Не удалось записать файл.",()->{
                byte[] buf=new byte[65536];
                try(InputStream in=code==SAVE
                    ? new ByteArrayInputStream(content.getBytes(java.nio.charset.StandardCharsets.UTF_8))
                    : new FileInputStream(source)) {
                    int n=in.read(buf);
                    if(n<=0 || cancelled) throw new InterruptedIOException();
                    try(OutputStream out=getContentResolver().openOutputStream(uri,"wt")) {
                        if(out==null) throw new IOException();
                        do {
                            if(cancelled) throw new InterruptedIOException();
                            out.write(buf,0,n);
                        } while((n=in.read(buf))!=-1);
                    }
                }
                runOnUiThread(()->{
                    if(cancelled || isDestroyed()) return;
                    if(code==SAVE) dirty=false;else transport.unsaved=false;
                });
                return code==SAVE?"Текст сохранён":"Запись сохранена";
            });
        }
    }
    @Override public void onBackPressed() {
        if(busy) { interrupt();return; }
        if(transport.recording()) { transport.stop();return; }
        if(catalog) { catalog=false;message="";build();return; }
        confirmReplace(this::finish);
    }
    @Override protected void onResume() {
        super.onResume();
        stateSaved=false;
        foreground=true;
        relief.setForegroundActive(true);
    }
    @Override protected void onPause() {
        foreground=false;
        relief.setForegroundActive(false);
        super.onPause();
    }
    @Override protected void onStop() {
        if(transport.recording()) transport.stop();
        transport.pause();
        super.onStop();
    }
    @Override protected void onDestroy() {
        interrupt();
        worker.shutdownNow();
        boolean preserve=stateSaved && !isFinishing();
        transport.release(preserve);
        if(!preserve) endExport();
        super.onDestroy();
    }
}
