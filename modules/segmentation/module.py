"""! @file
@brief Segmentation module - see seg_core.py.
"""
from . import seg_core as sc

MANIFEST = {
    "id":          "segmentation",
    "name":        "Segmentation (masks)",
    "version":     "1.0.1",
    "description": "Turns segmenter output into region masks for the Segment buttons, the pipeline "
                   "and the background sweep.",
    "core":        False,
    "requires":    [],
    "after":       ["boxes"],
    "pip":         [],  # vtracer fits smoother SVG paths; OpenCV contours otherwise
    "pip_optional": ["vtracer"],
}


def register(host):
    sc._bind(host)
    # loaded after boxes: while it is off masks are stored outside the regions (sc.save_masks)
    boxes_on = host.get_service("boxes") is not None
    host.register_feature("ai.segment", "Segment (masks)", section="ai_tooling",
                          section_label="AI Tooling", default="write")
    host.add_route("/api/bulk_segment", sc.bulk_segment, methods=["POST"], feature="ai.segment", level="write")
    host.add_route("/api/segment", sc.api_segment, methods=["POST"], feature="ai.segment", level="write")
    host.add_button("ai_tools", "segment", "Segment", url="/api/segment", feature="ai.segment",
                    busy="Segmenting...", on_done="apply" if boxes_on else "reload",
                    title="Run the picked segmenter (Models > Segmentation) on this image and add masked regions for the whitelisted classes.")
    host.add_button("gallery_bulk", "segment", "Segment", url="/api/bulk_segment", needs="selection",
                    feature="ai.segment", busy="Segmenting...", on_done="reload",
                    title="Run the picked segmenter on every selected image, adding masked regions for the whitelisted classes")

    # Pipeline: the segment node's box-masking hook (run_pipeline seg_fn).
    host.register_pipeline_stage("segment_boxes", sc._segment_boxes, label="Segment (masks)")

    # AI action target "segment": prompted masks merged into the file's regions (its masks
    # field while the boxes module is off)
    def _action(fp, bgr, meta, action):
        new = sc._segment_regions(bgr, action.get("prompt", ""))
        if new:
            sc.save_masks(fp, new)
        return new
    host.register_action_target("segment", _action)

    # the editor's AI picker: everything the picked model finds, as regions for the editor;
    # while the boxes module is off they are stored as masks here instead
    def _picker_run(action_id, fp, bgr, meta):
        regs = sc._segment_regions(bgr, "") or []
        if not regs:
            return {"regions": [], "note": sc.tr("msg.none")}
        if boxes_on:
            return {"regions": [{**r, "confirmed": False} for r in regs], "note": None}
        n = sc.store_masks(fp, regs)
        return {"regions": [], "note": sc.tr("msg.stored." + ("one" if n == 1 else "other"), n=n)}
    host.register_ai_actions("segment", lambda: [{"id": "all", "label": "Segment objects (picked model)", "target": "segment"}],
                             _picker_run, feature="ai.segment")

    # background sweep: polygons -> mask_svg on the instances the core built
    def _masks(instances, width, height):
        for inst in instances:
            poly = inst.get("polygon")
            if poly:
                inst["mask_svg"] = sc._polygon_mask_svg(poly, width, height)
    host.on("regions.masks", _masks)

    if not boxes_on:
        host.register_overlay("masks", sc.overlay, feature="ai.segment", label="Masks")

    host.provide_service("segmentation", {
        "save_masks": sc.save_masks, "store_masks": sc.store_masks, "stored_masks": sc.stored_masks,
        "segment_boxes": sc._segment_boxes, "segment_image": sc._segment_image,
        "segment_regions": sc._segment_regions, "attach_masks": sc._attach_masks,
        "polygon_to_mask_svg": sc._polygon_mask_svg,
        "mask_to_svg_paths": sc.mask_svg.mask_to_svg_paths,
        "svg_d_to_points": sc.mask_svg.svg_d_to_points, "rasterize": sc.mask_svg.rasterize,
    })
    host.logger.info("segmentation module: routes, pipeline stage, action target, masks hook")