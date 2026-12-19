# ═══════════════════════════════════════════════════════════════════════
# التعديل 1: النسب المئوية في HIC Distribution
# المكان: داخل `with bento_c1:` — استبدل من سطر `hic_counts = df_hic_strict.groupby...`
# لحد سطر `fig_hic.update_traces(...)` (الـ update_layout والـ plotly_chart زي ما هم)
# ═══════════════════════════════════════════════════════════════════════
                    hic_counts = df_hic_strict.groupby("HIC").agg(Volume=("Request ID", "count")).reset_index().sort_values(by="Volume", ascending=False)
                    hic_counts["Pct"] = (hic_counts["Volume"] / hic_counts["Volume"].sum() * 100).round(1)
                    fig_hic = px.bar(
                        hic_counts, x="HIC", y="Volume",
                        text=hic_counts.apply(lambda r: f"{int(r['Volume']):,}<br>({r['Pct']}%)", axis=1),
                        color_discrete_sequence=["#2563eb"],
                        labels={"Volume": "Tickets Count", "HIC": "Insurance Provider"},
                    )
                    fig_hic.update_traces(
                        textposition="outside", textfont_size=10,
                        customdata=hic_counts["Pct"],
                        hovertemplate="<b>%{x}</b><br>Tickets: %{y:,}<br>Share: %{customdata}%<extra></extra>",
                    )


# ═══════════════════════════════════════════════════════════════════════
# التعديل 2: نجوم الأسبوع الثلاثة (آخر 7 أيام داتا)
# المكان: في TAB 1، بعد بلوك الـ MVP SPOTLIGHT مباشرة
# (قبل سطر: `if is_admin():` اللي بعده `with st.expander("🛠️ System Debug Info`)
# بنفس مستوى المسافات (4 spaces) زي بلوك 0B
# بيستخدم نفس دالة الترتيب الموجودة _compute_top_performers_snapshot
# ═══════════════════════════════════════════════════════════════════════
    # ── 0C. STARS OF THE WEEK (آخر 7 أيام) ──
    _wk_to = df_raw["Date Only"].dropna().max() if not df_raw.empty else None
    if _wk_to is not None and pd.notna(_wk_to):
        _wk_from = _wk_to - timedelta(days=6)
        _wk_target = resolve_effective_target(_wk_from, _wk_to, run_overrides, global_target)[0]
        _, _wk_top3 = _compute_top_performers_snapshot(
            df_raw, df_quality,
            df_bonus_raw if "df_bonus_raw" in globals() else pd.DataFrame(),
            df_roster, df_out_req, run_overrides, _wk_from, _wk_to, _wk_target,
        )
        if _wk_top3:
            _fb_av = "https://cdn-icons-png.flaticon.com/512/3135/3135715.png"
            _wk_cards = ""
            for (_medal, _col), _s in zip([("🥇", "#f59e0b"), ("🥈", "#94a3b8"), ("🥉", "#d97706")], _wk_top3):
                _nm = _s["expert"]
                _ph = html.escape(_get_expert_photo(_nm))
                _can_see = is_admin() or _nm == my_agent_name()
                _sub = (f"🎯 {_s['ach']:.0f}% · ✅ {_s['qual']:.1f}% · {_s['cpd']} cases/day"
                        if _can_see else "⭐ Star of the Week")
                _wk_cards += (
                    f'<div style="flex:1; min-width:210px; background:var(--surface); border:2px solid {_col}; '
                    f'border-radius:16px; padding:14px 16px; display:flex; align-items:center; gap:12px; box-shadow:var(--shadow);">'
                    f'<img src="{_ph}" referrerpolicy="no-referrer" onerror="this.onerror=null;this.src=\'{_fb_av}\'" '
                    f'style="width:64px; height:64px; border-radius:50%; object-fit:cover; object-position:top; border:3px solid {_col};">'
                    f'<div><div style="font-size:1.05rem; font-weight:800; color:var(--ink);">{_medal} {html.escape(_nm)}</div>'
                    f'<div style="font-size:0.8rem; color:var(--muted); font-weight:600; margin-top:3px;">{_sub}</div></div></div>'
                )
            st.markdown(
                f'<div style="font-size:1.05rem; font-weight:800; color:var(--ink); margin:6px 0 8px;">'
                f'🌟 Stars of the Week <span style="font-size:0.82rem; color:var(--muted); font-weight:600;">({_wk_from} → {_wk_to})</span></div>'
                f'<div style="display:flex; gap:14px; flex-wrap:wrap; margin-bottom:18px;">{_wk_cards}</div>',
                unsafe_allow_html=True,
            )
