from django.apps import AppConfig


class TimetableConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.timetable'

    def ready(self):
        # 1. Register Archive Blocker in Academics registry
        try:
            from apps.academics.services import register_archive_blocker
            from apps.timetable.models import TimetableEntry, Period

            def timetable_archive_blocker(entity_type, entity_obj):
                if entity_type == 'academic_year':
                    count = TimetableEntry.objects.filter(academic_year=entity_obj, is_active=True).count()
                    if count > 0:
                        return True, f"Academic year '{entity_obj.name}' has {count} active timetable entries."
                elif entity_type == 'section':
                    count = TimetableEntry.objects.filter(section=entity_obj, is_active=True).count()
                    if count > 0:
                        return True, f"Section '{entity_obj.name}' has {count} active timetable entries."
                elif entity_type == 'subject':
                    count = TimetableEntry.objects.filter(subject=entity_obj, is_active=True).count()
                    if count > 0:
                        return True, f"Subject '{entity_obj.name}' has {count} active timetable entries."
                elif entity_type in ('shift', 'shift_change', 'shift_time_change'):
                    count = Period.objects.filter(shift=entity_obj, is_active=True).count()
                    if count > 0:
                        return True, f"Shift '{entity_obj.name}' has {count} active periods. Period times must stay inside shift times."
                return False, ""

            register_archive_blocker(timetable_archive_blocker, prepend=True)
        except Exception:
            pass

        # 2. Register Subject Assignment Listener in Staff registry
        try:
            from apps.staff.services import register_subject_assignment_listener
            from apps.core.services import record_audit_event
            from apps.timetable.models import TimetableEntry, TeachingDay

            class TimetableSubjectAssignmentListener:
                @staticmethod
                def before(section, subject, new_staff):
                    clashes_list = []
                    active_entries = TimetableEntry.objects.filter(
                        section=section,
                        subject=subject,
                        is_active=True
                    ).select_related('period')

                    for entry in active_entries:
                        clashes = TimetableEntry.objects.filter(
                            staff=new_staff,
                            academic_year=section.academic_year,
                            weekday=entry.weekday,
                            is_active=True,
                            start_time__lt=entry.end_time,
                            end_time__gt=entry.start_time
                        ).exclude(section=section, subject=subject).select_related('section', 'subject')

                        if clashes.exists():
                            clash = clashes.first()
                            day_name = TeachingDay.WEEKDAY_NAMES.get(entry.weekday, str(entry.weekday))
                            clashes_list.append(
                                f"Teacher {new_staff.full_name} is already scheduled to teach {clash.subject.name} "
                                f"in section {clash.section.name} at {clash.start_time.strftime('%H:%M')}-{clash.end_time.strftime('%H:%M')} on {day_name}."
                            )
                    return clashes_list

                @staticmethod
                def after(section, subject, old_staff, new_staff, actor):
                    entries = list(
                        TimetableEntry.objects.filter(
                            section=section,
                            subject=subject,
                            is_active=True
                        )
                    )
                    for entry in entries:
                        entry.staff = new_staff
                        entry.save()

                    if entries:
                        record_audit_event(
                            actor=actor,
                            event_type="timetable.entries_repointed",
                            object_type="Section",
                            object_id=str(section.pk),
                            metadata={
                                "section_id": str(section.pk),
                                "section_name": section.name,
                                "subject_id": str(subject.pk),
                                "subject_name": subject.name,
                                "old_teacher": old_staff.full_name if old_staff else None,
                                "new_teacher": new_staff.full_name,
                                "repointed_count": len(entries),
                            }
                        )

            register_subject_assignment_listener(TimetableSubjectAssignmentListener)
        except Exception:
            pass

        # 3. Register Staff Change Blocker in Staff registry
        try:
            from apps.staff.services import register_staff_change_blocker
            from apps.timetable.models import TimetableEntry

            def timetable_staff_change_blocker(action, **kwargs):
                staff = kwargs.get('staff')
                if action == 'remove_shift':
                    removed_shifts = kwargs.get('removed_shifts', [])
                    if staff and removed_shifts:
                        active_count = TimetableEntry.objects.filter(
                            staff=staff,
                            period__shift__in=removed_shifts,
                            is_active=True
                        ).count()
                        if active_count > 0:
                            return True, f"Cannot remove shift: teacher {staff.full_name} has {active_count} active timetable entries in this shift."
                    return False, ""
                elif action == 'status_change':
                    if staff:
                        active_count = TimetableEntry.objects.filter(
                            staff=staff,
                            is_active=True
                        ).count()
                        return {
                            "affected_count": active_count,
                            "message": f"{active_count} active timetable entries are affected."
                        }
                    return {"affected_count": 0, "message": ""}
                return False, ""

            register_staff_change_blocker(timetable_staff_change_blocker)
        except Exception:
            pass

        # 4. Register Teacher Today Schedule Provider in Staff registry
        try:
            from apps.staff.services import register_teacher_today_schedule_provider
            from apps.timetable.selectors import get_teacher_today_schedule

            register_teacher_today_schedule_provider(get_teacher_today_schedule)
        except Exception:
            pass
