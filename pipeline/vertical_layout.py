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

            brightness = layout.get(
                "background_brightness", -0.10
            )
            fg_width = max(2, int(self.width * 1.08) // 2 * 2)

            if layout.get('fast_background'):
                bw=max(2,self.width//6*2); bh=max(2,self.height//6*2)
                return (
                    '[0:v]split=2[bg][fg];'
                    f'[bg]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},'
                    f'gblur=sigma={max(.1,float(blur)/3)},eq=brightness={brightness}:saturation=1.18,'
                    f'scale={self.width}:{self.height},setsar=1[background];'
                    f'[fg]scale={fg_width}:{self.height}:force_original_aspect_ratio=decrease:force_divisible_by=2,'
                    f'crop=min(iw\\,{self.width}):min(ih\\,{self.height}),eq=contrast=1.05:saturation=1.10,setsar=1[foreground];'
                    '[background][foreground]overlay=(W-w)/2:(H-h)/2[vertical]'
                )
            return (
                "[0:v]split=2[bg][fg];"

                f"[bg]scale={self.width}:{self.height}"
                ":force_original_aspect_ratio=increase,"
                f"crop={self.width}:{self.height},"
                f"gblur=sigma={blur},"
                f"eq=brightness={brightness}:saturation=1.18,"
                "setsar=1[background];"

                f"[fg]scale={fg_width}:{self.height}"
                ":force_original_aspect_ratio=decrease"
                ":force_divisible_by=2,"
                f"crop=min(iw\\,{self.width}):min(ih\\,{self.height}),"
                "eq=contrast=1.05:saturation=1.10,"
                "setsar=1[foreground];"

                "[background][foreground]"
                "overlay=(W-w)/2:(H-h)/2"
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