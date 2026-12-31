class VerticalLayout:

    def __init__(self, config):

        self.config = config

        video = config["video"]

        self.width = video.get("width", 1080)
        self.height = video.get("height", 1920)

    def build_filter(self):

        layout = self.config.get("layout", {})

        mode = layout.get(
            "mode",
            "blurred_background"
        )

        if mode == "blurred_background":

            blur = layout.get(
                "background_blur", 25
            )

            sound_profile = str(
                layout.get("sound_profile")
                or self.config.get("editing_v12", {}).get("sound_profile")
                or ""
            ).strip().lower()
            edit_style = str(
                layout.get("edit_style")
                or self.config.get("editing_v12", {}).get("edit_style")
                or ""
            ).strip().lower()
            if not edit_style:
                if sound_profile == "phonk":
                    edit_style = "podcast"
                elif sound_profile == "mystery":
                    edit_style = "mystery"
                elif sound_profile == "comedy":
                    edit_style = "comedy"
                else:
                    try:
                        from pipeline.music_library import resolve_edit_style
                        edit_style = resolve_edit_style(self.config)
                    except Exception:
                        edit_style = "default"

            default_brightness = {
                "podcast": -0.42,
                "mystery": -0.38,
                "comedy": -0.05,
                "sports": -0.08,
            }.get(edit_style, -0.10)
            brightness = layout.get("background_brightness", default_brightness)

            if edit_style == "podcast":
                # Dark cinema podcast editorial: B&W 0.85s cold open + crisp multi-cam step cuts
                fg_grade = (
                    "eq=contrast=1.16:saturation=0.72:brightness=-0.02,"
                    "hue=s=0:enable='between(t\\,0\\,0.85)',unsharp=5:5:0.55:5:5:0.0"
                )
                bg_vig = "vignette=PI/4.0"
                zoom_expr = "1+0.09*gt(mod(t\\,3.8)\\,1.9)"
                bg_sat = "0.45"
            elif edit_style == "mystery":
                # Nocturnal cold-slate casefile grade: teal shadows + creeping suspense push + snap cuts
                fg_grade = (
                    "eq=contrast=1.18:saturation=0.56:brightness=-0.04,"
                    "colorbalance=rs=-0.06:gs=0.02:bs=0.10,unsharp=5:5:0.60:5:5:0.0"
                )
                bg_vig = "vignette=PI/3.5"
                zoom_expr = "1+0.065*min(1\\,t/30)+0.055*gt(mod(t\\,5.2)\\,3.4)"
                bg_sat = "0.35"
            elif edit_style == "comedy":
                # Vibrant meme & gaming hyper-pop: OLED color boost + snappy 2.4s punch-zooms
                fg_grade = "eq=contrast=1.13:saturation=1.28:brightness=0.025,unsharp=5:5:0.55:5:5:0.0"
                bg_vig = "vignette=PI/6.5"
                zoom_expr = "1+0.075*exp(-mod(t\\,2.4)*7.5)+0.045*gt(mod(t\\,4.8)\\,2.4)"
                bg_sat = "1.38"
            elif edit_style == "sports":
                # Crisp stadium action pop + beat zoom snaps
                fg_grade = "eq=contrast=1.14:saturation=1.22:brightness=0.02,unsharp=5:5:0.60:5:5:0.0"
                bg_vig = "vignette=PI/5.8"
                zoom_expr = "1+0.065*exp(-mod(t\\,3.0)*6.0)+0.04*gt(mod(t\\,6.0)\\,3.0)"
                bg_sat = "1.26"
            else:
                fg_grade = "eq=contrast=1.08:saturation=1.18:brightness=0.018,unsharp=5:5:0.45:5:5:0.0"
                bg_vig = "vignette=PI/5.5"
                zoom_expr = "1+0.06*exp(-t*3.2)+0.050*pow(max(0\\,sin(PI*t/3.8))\\,2)"
                bg_sat = "1.22"

            fg_filter = (
                f'[fg]scale={self.width}:{self.height}:force_original_aspect_ratio=decrease:force_divisible_by=2,'
                f'{fg_grade},format=rgba,'
                f'pad={self.width}:{self.height}:(ow-iw)/2:(oh-ih)/2:color=black@0,'
                f"scale=w='trunc({self.width}*({zoom_expr})/2)*2':h='trunc({self.height}*({zoom_expr})/2)*2':flags=fast_bilinear:eval=frame,"
                f'crop={self.width}:{self.height}:(iw-{self.width})/2:(ih-{self.height})/2,setsar=1[foreground];'
            )

            if layout.get('fast_background'):
                bw=max(2,self.width//6*2); bh=max(2,self.height//6*2)
                return (
                    '[0:v]split=2[bg][fg];'
                    f'[bg]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},'
                    f'gblur=sigma={max(.1,float(blur)/3)},eq=brightness={brightness}:saturation={bg_sat},'
                    f'scale={self.width}:{self.height},{bg_vig},setsar=1[background];'
                    + fg_filter
                    + '[background][foreground]overlay=0:0[vertical]'
                )
            return (
                "[0:v]split=2[bg][fg];"

                f"[bg]scale={self.width}:{self.height}"
                ":force_original_aspect_ratio=increase,"
                f"crop={self.width}:{self.height},"
                f"gblur=sigma={blur},"
                f"eq=brightness={brightness}:saturation={bg_sat},"
                f"{bg_vig},setsar=1[background];"
                + fg_filter
                + "[background][foreground]"
                "overlay=0:0"
                "[vertical]"
            )

        return (
            f"[0:v]scale={self.width}:{self.height}"
            ":force_original_aspect_ratio=decrease"
            ":force_divisible_by=2,"
            f"pad={self.width}:{self.height}"
            ":(ow-iw)/2:(oh-ih)/2,"
            "setsar=1[vertical]"
        )